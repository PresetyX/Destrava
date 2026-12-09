"""Perfil do usuário: horário de sono, "hora livre" e calibração dos story points.

O perfil fica na conta (e-mail do Google) e vale para o backend inteiro, que
atende uma conta por vez (um token do Google por máquina). Ao entrar, o perfil
da conta é aplicado:
    - sono -> config.HORARIO_DORMIR / config.HORARIO_ACORDAR (agenda_engine,
      encaixe_pomodoro e Supervisor leem esses valores na hora do cálculo);
    - hora livre (min_free_slot_minutes) -> config.DURACAO_MINIMA_LIVRE: menor
      lacuna da agenda que conta como horário livre para encaixar uma tarefa
      (perfis sem esse campo continuam com o padrão de 30 minutos);
    - calibração -> pomodoro.MINUTOS_POR_STORY_POINT (tempo de cada story point);
    - horários fixos (aula, trabalho... fora do Google Agenda) ->
      config.HORARIOS_FIXOS: o Supervisor avisa quando um evento cai neles.

TODO(BD): o perfil ainda fica em data/perfis.json. Quando o banco de dados dos
story points estiver pronto, trocar _ler_perfis/_gravar_perfis pelo acesso ao
banco (o resto do módulo não muda).

Rotas:
    GET  /perfil                      perfil da conta (onboarding pendente?)
    PUT  /perfil/sono                 salva os horários de dormir e acordar
    PUT  /perfil/hora-livre           salva o tempo mínimo de uma "hora livre"
    PUT  /perfil/horarios-fixos       salva os horários fixos (lista, pode ser vazia)
    POST /perfil/tutorial             decide e registra a primeira exibição do tutorial
    POST /perfil/restaurar            volta sono, hora livre e story points ao padrão
    POST /perfil/interpretar          lê "11 da noite", "7h30", "1h30"...
"""

import json
import statistics
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, StrictInt

from destrava.core import config, horarios_fixos, pomodoro
from destrava.core.horario import (
    interpretar_duracao,
    interpretar_horario,
    numero_sem_unidade,
    opcoes_de_horario,
    relogio_sem_unidade,
)

router = APIRouter()

CAMINHO_PERFIS = config.RAIZ_PROJETO / "data" / "perfis.json"
ARQUIVO_CONSENTIMENTO = config.RAIZ_PROJETO / "consentimento.json"
_LOCK = Lock()

# Valores de fábrica (config.py e pomodoro.py), restaurados ao trocar de conta.
_PADRAO_DORMIR = config.HORARIO_DORMIR
_PADRAO_ACORDAR = config.HORARIO_ACORDAR
_PADRAO_MINUTOS_SP = pomodoro.MINUTOS_POR_STORY_POINT
_PADRAO_MIN_FREE_SLOT = config.MIN_FREE_SLOT_MINUTOS_PADRAO

SONO_MINIMO_HORAS = 3
SONO_MAXIMO_HORAS = 14
MINUTOS_SP_MINIMO = 5
MINUTOS_SP_MAXIMO = 8 * 60
MIN_FREE_SLOT_MINIMO = config.MIN_FREE_SLOT_MINUTOS_MINIMO
MIN_FREE_SLOT_MAXIMO = config.MIN_FREE_SLOT_MINUTOS_MAXIMO

_email_ativo: str | None = None


# ---------------------------------------------------------------------------
# Armazenamento (TODO(BD): trocar pelo banco)
# ---------------------------------------------------------------------------


def _ler_perfis() -> dict[str, dict[str, Any]]:
    if not CAMINHO_PERFIS.exists():
        return {}
    try:
        return json.loads(CAMINHO_PERFIS.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _gravar_perfis(perfis: dict[str, dict[str, Any]]) -> None:
    CAMINHO_PERFIS.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=CAMINHO_PERFIS.parent) as pasta:
        temporario = Path(pasta) / CAMINHO_PERFIS.name
        temporario.write_text(json.dumps(perfis, ensure_ascii=False, indent=2), encoding="utf-8")
        temporario.replace(CAMINHO_PERFIS)


def obter_perfil(email: str) -> dict[str, Any]:
    with _LOCK:
        return _ler_perfis().get(email.lower(), {})


def _atualizar_perfil(email: str, **campos: Any) -> dict[str, Any]:
    with _LOCK:
        perfis = _ler_perfis()
        perfil = perfis.setdefault(email.lower(), {})
        perfil.update(campos, atualizado_em=datetime.now(config.FUSO).isoformat())
        _gravar_perfis(perfis)
        return perfil


# ---------------------------------------------------------------------------
# Conta ativa
# ---------------------------------------------------------------------------


def min_free_slot_do_perfil(perfil: dict[str, Any]) -> int:
    """Minutos mínimos de uma "hora livre" do perfil; 30 se faltar ou for inválido.

    Retrocompatível: perfis salvos antes deste campo (ou com um valor fora da
    faixa, editado à mão no JSON) ficam com o padrão.
    """
    valor = perfil.get("min_free_slot_minutes")
    if isinstance(valor, bool) or not isinstance(valor, int):
        return _PADRAO_MIN_FREE_SLOT
    if not MIN_FREE_SLOT_MINIMO <= valor <= MIN_FREE_SLOT_MAXIMO:
        return _PADRAO_MIN_FREE_SLOT
    return valor


def aplicar_perfil(perfil: dict[str, Any]) -> None:
    """Aplica o sono, a hora livre e a calibração do perfil (ou os padrões, se faltarem)."""
    sono = perfil.get("sono") or {}
    config.HORARIO_DORMIR = time.fromisoformat(sono["dormir"]) if "dormir" in sono else _PADRAO_DORMIR
    config.HORARIO_ACORDAR = time.fromisoformat(sono["acordar"]) if "acordar" in sono else _PADRAO_ACORDAR
    calibracao = perfil.get("calibracao") or {}
    pomodoro.MINUTOS_POR_STORY_POINT = int(calibracao.get("minutos_por_story_point") or _PADRAO_MINUTOS_SP)
    config.DURACAO_MINIMA_LIVRE = timedelta(minutes=min_free_slot_do_perfil(perfil))
    config.HORARIOS_FIXOS = horarios_fixos_do_perfil(perfil)


def horarios_fixos_do_perfil(perfil: dict[str, Any]) -> list[dict[str, Any]]:
    """Horários fixos do perfil; lista vazia se faltar ou estiver inválido (editado à mão)."""
    try:
        return horarios_fixos.validar_blocos(perfil.get("horarios_fixos") or [])
    except (ValueError, AttributeError, TypeError):
        return []


def ativar_conta(email: str | None) -> None:
    """Torna `email` a conta ativa e aplica o perfil dela."""
    global _email_ativo
    _email_ativo = email.lower() if email else None
    aplicar_perfil(obter_perfil(_email_ativo) if _email_ativo else {})


def ativar_conta_salva() -> None:
    """Na subida do backend: reativa a última conta que entrou (consentimento.json)."""
    try:
        email = json.loads(ARQUIVO_CONSENTIMENTO.read_text(encoding="utf-8")).get("email")
    except (OSError, json.JSONDecodeError):
        email = None
    ativar_conta(email)


def email_ativo() -> str | None:
    return _email_ativo


def _conta(email: str | None) -> str:
    conta = (email or _email_ativo or "").strip().lower()
    if not conta:
        raise HTTPException(status_code=401, detail="Entre com sua conta Google para salvar o perfil.")
    return conta


# ---------------------------------------------------------------------------
# Regras
# ---------------------------------------------------------------------------


def horas_de_sono(dormir: time, acordar: time) -> float:
    minutos = (acordar.hour * 60 + acordar.minute) - (dormir.hour * 60 + dormir.minute)
    return (minutos % (24 * 60)) / 60


def calcular_minutos_por_story_point(respostas: list[int | None], pontos: list[int]) -> float:
    """Minutos de trabalho por story point a partir das respostas de calibração.

    "Não sei" (None) vale o padrão do dataset: os story points da tarefa vezes
    o padrão de fábrica (60 min). Não há mínimo de respostas: com todas em
    "Não sei", o resultado é o próprio padrão. Para ser robusto a um chute
    muito fora da curva, descarta as razões (minutos / pontos) mais de 3x acima
    ou abaixo da mediana e usa a média ponderada pelos pontos (soma dos minutos
    / soma dos pontos): tarefas grandes pesam mais que as de 1 ponto, cujo
    tempo varia mais.
    """
    pares = [
        (resposta if resposta is not None else ponto * _PADRAO_MINUTOS_SP, ponto)
        for resposta, ponto in zip(respostas, pontos)
    ]
    mediana = statistics.median(r / p for r, p in pares)
    filtrados = [(r, p) for r, p in pares if mediana / 3 <= r / p <= mediana * 3] or pares
    media = sum(r for r, _ in filtrados) / sum(p for _, p in filtrados)
    return min(max(media, MINUTOS_SP_MINIMO), MINUTOS_SP_MAXIMO)


def salvar_calibracao(minutos_por_sp: float, respostas: list[int | None]) -> None:
    """Aplica a calibração e, com uma conta ativa, grava no perfil dela.

    A calibração vale como ``observacoes`` tarefas na média (as respostas
    conhecidas; pelo menos 1). Cada tarefa concluída depois soma uma
    observação (registrar_tempo_real).
    """
    minutos = round(minutos_por_sp)
    pomodoro.MINUTOS_POR_STORY_POINT = minutos
    if _email_ativo:
        _atualizar_perfil(
            _email_ativo,
            calibracao={
                "minutos_por_story_point": minutos,
                "media": float(minutos_por_sp),
                "observacoes": max(1, sum(r is not None for r in respostas)),
                "respostas": respostas,
            },
        )


def registrar_tempo_real(minutos_por_sp: float) -> float:
    """Soma o tempo real de uma tarefa concluída à média da conta e passa a usá-la.

    Média ponderada: (média x observações + nova) / (observações + 1). O
    resultado (entre 5 e 480 min) vira pomodoro.MINUTOS_POR_STORY_POINT, que
    converte story points em minutos no planejamento, no replanejamento e no
    encaixe. Com uma conta ativa, fica salvo na calibração do perfil.
    Returns: a nova média (sem arredondar).
    """
    calibracao = (obter_perfil(_email_ativo).get("calibracao") or {}) if _email_ativo else {}
    media = calibracao.get("media", calibracao.get("minutos_por_story_point"))
    if media is None:
        media = float(pomodoro.MINUTOS_POR_STORY_POINT)
    observacoes = calibracao.get("observacoes")
    if not isinstance(observacoes, int) or observacoes < 1:
        respostas = calibracao.get("respostas") or []
        observacoes = max(1, sum(r is not None for r in respostas))
    nova = (float(media) * observacoes + float(minutos_por_sp)) / (observacoes + 1)
    nova = min(max(nova, MINUTOS_SP_MINIMO), MINUTOS_SP_MAXIMO)
    pomodoro.MINUTOS_POR_STORY_POINT = round(nova)
    if _email_ativo:
        _atualizar_perfil(
            _email_ativo,
            calibracao={
                **calibracao,
                "minutos_por_story_point": round(nova),
                "media": nova,
                "observacoes": observacoes + 1,
            },
        )
    return nova


def validar_min_free_slot(minutos: int) -> int:
    """Confere a faixa da hora livre. Raises: ValueError com a mensagem para o usuário."""
    if not MIN_FREE_SLOT_MINIMO <= minutos <= MIN_FREE_SLOT_MAXIMO:
        raise ValueError(
            f"Escolha uma hora livre entre {MIN_FREE_SLOT_MINIMO} e {MIN_FREE_SLOT_MAXIMO} minutos "
            f"(você informou {minutos} min)."
        )
    return minutos


def _resumo(email: str) -> dict[str, Any]:
    perfil = obter_perfil(email)
    calibracao = perfil.get("calibracao")
    return {
        "email": email,
        "sono": perfil.get("sono"),
        # Se o usuário já escolheu a hora livre, e o valor que vale (padrão 30).
        "min_free_slot_configurado": "min_free_slot_minutes" in perfil,
        "min_free_slot_minutes": min_free_slot_do_perfil(perfil),
        # Se o usuário já respondeu a pergunta (mesmo que "Não tenho"), e os blocos.
        "horarios_fixos_configurado": "horarios_fixos" in perfil,
        "horarios_fixos": horarios_fixos_do_perfil(perfil),
        "calibracao": (
            {"minutos_por_story_point": calibracao["minutos_por_story_point"]} if calibracao else None
        ),
        "minutos_por_story_point": pomodoro.MINUTOS_POR_STORY_POINT
        if email == _email_ativo
        else (calibracao or {}).get("minutos_por_story_point", _PADRAO_MINUTOS_SP),
    }


# ---------------------------------------------------------------------------
# Rotas
# ---------------------------------------------------------------------------


class SonoRequest(BaseModel):
    email: str | None = None
    dormir: str
    acordar: str


class HoraLivreRequest(BaseModel):
    email: str | None = None
    # Inteiro de verdade: "45" (texto) ou 45.5 não passam; a faixa é conferida na rota.
    min_free_slot_minutes: StrictInt


class HorarioFixo(BaseModel):
    nome: str | None = None
    dias: list[StrictInt]
    inicio: str
    fim: str


class HorariosFixosRequest(BaseModel):
    email: str | None = None
    horarios: list[HorarioFixo]
class TutorialRequest(BaseModel):
    email: str
    ja_exibido: bool = False


class RestaurarRequest(BaseModel):
    email: str | None = None


class InterpretarRequest(BaseModel):
    texto: str
    # duracao: calibração (número solto -> pergunta a unidade);
    # minutos: hora livre (número solto = minutos, a pergunta já fala em minutos).
    tipo: Literal["dormir", "acordar", "duracao", "minutos"]


def _horario(texto: str, tipo: Literal["dormir", "acordar"]) -> time:
    try:
        return time.fromisoformat(texto.strip())
    except ValueError:
        pass
    valor = interpretar_horario(texto, tipo)
    if valor is None:
        verbo = "dormir" if tipo == "dormir" else "acordar"
        raise HTTPException(
            status_code=422,
            detail=f"Não entendi o horário de {verbo} \"{texto}\". Tente algo como 23h, 23:30 ou 7 da manhã.",
        )
    return valor


@router.get("/perfil")
def ler_perfil(email: str | None = None) -> dict[str, Any]:
    return _resumo(_conta(email))


@router.post("/perfil/tutorial")
def registrar_tutorial(corpo: TutorialRequest) -> dict[str, bool]:
    """Reserva o tutorial para uma única visita ou importa uma exibição anterior."""
    conta = _conta(None)
    if corpo.email.strip().lower() != conta:
        raise HTTPException(status_code=403, detail="A conta do tutorial deve ser a conta Google ativa.")

    with _LOCK:
        perfis = _ler_perfis()
        perfil = perfis.setdefault(conta, {})
        if perfil.get("tutorial_exibido") is True:
            return {"exibir": False}
        perfil["tutorial_exibido"] = True
        _gravar_perfis(perfis)

    return {"exibir": not corpo.ja_exibido}


@router.put("/perfil/sono")
def salvar_sono(corpo: SonoRequest) -> dict[str, Any]:
    conta = _conta(corpo.email)
    dormir = _horario(corpo.dormir, "dormir")
    acordar = _horario(corpo.acordar, "acordar")
    horas = horas_de_sono(dormir, acordar)
    if not SONO_MINIMO_HORAS <= horas <= SONO_MAXIMO_HORAS:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Dormindo às {dormir:%H:%M} e acordando às {acordar:%H:%M} são {horas:.1f} h de sono. "
                f"Informe um sono entre {SONO_MINIMO_HORAS} e {SONO_MAXIMO_HORAS} horas."
            ),
        )
    _atualizar_perfil(conta, sono={"dormir": f"{dormir:%H:%M}", "acordar": f"{acordar:%H:%M}"})
    if conta == _email_ativo or _email_ativo is None:
        ativar_conta(conta)
    return _resumo(conta)


@router.put("/perfil/hora-livre")
def salvar_hora_livre(corpo: HoraLivreRequest) -> dict[str, Any]:
    """Tempo mínimo (minutos) de uma lacuna na agenda para contar como horário livre."""
    conta = _conta(corpo.email)
    try:
        minutos = validar_min_free_slot(corpo.min_free_slot_minutes)
    except ValueError as erro:
        raise HTTPException(status_code=422, detail=str(erro)) from erro
    _atualizar_perfil(conta, min_free_slot_minutes=minutos)
    if conta == _email_ativo or _email_ativo is None:
        ativar_conta(conta)
    return _resumo(conta)


@router.put("/perfil/horarios-fixos")
def salvar_horarios_fixos(corpo: HorariosFixosRequest) -> dict[str, Any]:
    """Horários fixos fora do sono (aula, trabalho...). Lista vazia = "Não tenho"."""
    conta = _conta(corpo.email)
    try:
        blocos = horarios_fixos.validar_blocos([h.model_dump() for h in corpo.horarios])
    except ValueError as erro:
        raise HTTPException(status_code=422, detail=str(erro)) from erro
    _atualizar_perfil(conta, horarios_fixos=blocos)
    if conta == _email_ativo or _email_ativo is None:
        ativar_conta(conta)
    return _resumo(conta)


def restaurar_padroes(email: str) -> None:
    """Grava no perfil os valores de fábrica de sono, hora livre e story points.

    Grava os padrões explicitamente (em vez de apagar os campos) para o chat
    não refazer as perguntas iniciais: a conta segue configurada, só que com os
    valores de fábrica. A calibração fica marcada com "padrao": "calibrar"
    no chat volta a calcular um valor próprio.
    """
    _atualizar_perfil(
        email,
        sono={"dormir": f"{_PADRAO_DORMIR:%H:%M}", "acordar": f"{_PADRAO_ACORDAR:%H:%M}"},
        min_free_slot_minutes=_PADRAO_MIN_FREE_SLOT,
        calibracao={"minutos_por_story_point": _PADRAO_MINUTOS_SP, "respostas": None, "padrao": True},
    )


@router.post("/perfil/restaurar")
def restaurar(corpo: RestaurarRequest) -> dict[str, Any]:
    """Volta sono (22h-6h), hora livre (30 min) e story point (60 min) ao padrão."""
    conta = _conta(corpo.email)
    restaurar_padroes(conta)
    if conta == _email_ativo or _email_ativo is None:
        ativar_conta(conta)
    return _resumo(conta)


@router.post("/perfil/interpretar")
def interpretar(corpo: InterpretarRequest) -> dict[str, Any]:
    """Lê a resposta do onboarding: {valor} é "HH:MM" (sono) ou minutos (duração), ou null.

    Quando a resposta é ambígua, valor é null e vem o que o chat precisa perguntar:
        - sono: {"opcoes": ["10:00", "22:00"]} ("10" para dormir: manhã ou noite?)
        - duracao e minutos: {"sem_unidade": 10} ("10": minutos, horas ou dias?)
          ou {"relogio": [2, 20]} ("2:20": 2h20 ou 2 min e 20 s?)
    """
    if corpo.tipo in ("duracao", "minutos"):
        numero = numero_sem_unidade(corpo.texto)
        if numero is not None:
            return {"valor": None, "sem_unidade": int(numero) if numero.is_integer() else numero}
        relogio = relogio_sem_unidade(corpo.texto)
        if relogio is not None:
            return {"valor": None, "relogio": list(relogio)}
        return {"valor": interpretar_duracao(corpo.texto)}
    opcoes = opcoes_de_horario(corpo.texto, corpo.tipo)
    if len(opcoes) > 1:
        return {"valor": None, "opcoes": [f"{opcao:%H:%M}" for opcao in opcoes]}
    return {"valor": f"{opcoes[0]:%H:%M}" if opcoes else None}
