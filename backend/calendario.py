"""Rotas /calendar/events e /auth: o painel Agenda e o login do frontend.

Contrato (frontend/src/services/calendar-service.ts e auth-service.ts). As
respostas de agenda seguem o envelope dos agentes (RespostaAgente):

    GET    /calendar/events?inicio&fim -> dados {eventos: [EventDto]}
    GET    /calendar/events/{id}       -> dados {evento: EventDto}
    POST   /calendar/events            -> dados {evento: EventDto}  (agente criar)
    PUT    /calendar/events/{id}       -> dados {evento: EventDto}  (agente editar)
    DELETE /calendar/events/{id}       -> dados {evento_id}         (agente excluir)
    POST   /calendar/events/{id}/concluir {tempo_gasto_minutos}
                                     -> {evento, conquista: {story_points, progresso}}
                                       -> dados {evento: EventDto}  (marca a etapa como feita)

    POST /auth/google/session {consent, scopes} -> {user, grantedScopes}
    POST /auth/logout                            -> 204

O login usa o mesmo OAuth de aplicativo desktop dos agentes (google_client):
na primeira vez o navegador da máquina do backend abre para autorizar e o
token fica salvo em token_calendar.json. É pensado para uso local, uma pessoa
por backend (como o chat).

Erros de agente voltam com status 200 e status "erro" no envelope (o frontend
mostra a mensagem). Falhas de infraestrutura (sem credentials.json, Google fora)
voltam como 503.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from googleapiclient.errors import HttpError
from pydantic import BaseModel, Field, StrictInt

from backend import perfil
from backend.database import (
    buscar_contexto_evento,
    buscar_storypoints_evento,
    registrar_conclusao,
    remover_eventos,
)
from destrava.core import pomodoro
from destrava.tools.criar import AgenteCriar
from destrava.tools.editar import (
    AgenteEditar,
    alteracao_de_conclusao,
    e_tarefa_do_plano,
    evento_resumido,
    fracao_do_trabalho,
    tarefa_concluida,
)
from destrava.tools.excluir import AgenteExcluir
from destrava.core import config
from destrava.core.google_client import (
    atualizar_evento,
    get_service,
    listar_eventos,
    listar_eventos_do_projeto,
    obter_evento,
)
from destrava.core.models import ErroInfo, Etapa, Fluxo, RespostaAgente

router = APIRouter()

# Para compatibilidade com testes que fazem monkeypatch destas funções.
# O import real é feito lazily dentro das funções para não importar torch em modo remoto.
def __getattr__(name: str):
    if name == "registrar_e_atualizar_modelo_usuario":
        from mlops.especializada import registrar_e_atualizar_modelo_usuario
        return registrar_e_atualizar_modelo_usuario
    if name == "registrar_e_atualizar_global":
        from mlops.global_training import registrar_e_atualizar_global
        return registrar_e_atualizar_global
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

# O primeiro get_service pode abrir o navegador: um fluxo OAuth por vez.
_lock_oauth = threading.Lock()

ARQUIVO_CONSENTIMENTO = config.RAIZ_PROJETO / "consentimento.json"


def _servico():
    """Serviço do Google com escopo de escrita (cobre a leitura também)."""
    try:
        with _lock_oauth:
            return get_service([config.ESCOPO_CALENDARIO])
    except FileNotFoundError as erro:
        raise HTTPException(status_code=503, detail=str(erro)) from erro
    except Exception as erro:
        raise HTTPException(
            status_code=503,
            detail=f"Não consegui acessar o Google Agenda: {erro}",
        ) from erro


def _converter_inicio_fim(dto: dict[str, Any]) -> dict[str, Any]:
    """Eventos de dia inteiro vêm só com a data: converte para ISO com fuso."""
    for campo in ("inicio", "fim"):
        valor = dto.get(campo)
        if isinstance(valor, str) and "T" not in valor:
            dia = datetime.fromisoformat(valor).replace(tzinfo=config.FUSO)
            dto[campo] = dia.isoformat()
    return dto


def _envelope_sucesso(acao: str, dados: dict) -> dict:
    fluxo = Fluxo(
        inicio=Etapa(etapa="validacao", status="ok"),
        meio=Etapa(etapa="google_calendar", status="ok"),
        fim=Etapa(etapa="conferencia", status="ok"),
    )
    return RespostaAgente(status="sucesso", acao=acao, dados=dados, fluxo=fluxo).model_dump(mode="json")


def _envelope_erro(acao: str, tipo: str, mensagem: str) -> dict:
    fluxo = Fluxo(
        inicio=Etapa(etapa="validacao", status="ok"),
        meio=Etapa(etapa="google_calendar", status="erro"),
        fim=Etapa(etapa="conferencia"),
    )
    return RespostaAgente(
        status="erro", acao=acao, fluxo=fluxo, erro=ErroInfo(tipo=tipo, mensagem=mensagem)
    ).model_dump(mode="json")


# ---------------------------------------------------------------------------
# Agenda
# ---------------------------------------------------------------------------


class EventoEscrita(BaseModel):
    titulo: str
    inicio: str
    fim: str
    descricao: str | None = None
    local: str | None = None
    recurrence: list[str] | None = None
    meta: str | None = None


@router.get("/calendar/events")
def listar(
    inicio: str | None = Query(default=None, description="ISO 8601; padrão: ontem"),
    fim: str | None = Query(default=None, description="ISO 8601; padrão: daqui a 60 dias"),
) -> dict:
    agora = datetime.now(config.FUSO).replace(hour=0, minute=0, second=0, microsecond=0)
    inicio = inicio or (agora - timedelta(days=1)).isoformat()
    fim = fim or (agora + timedelta(days=60)).isoformat()
    servico = _servico()
    try:
        brutos = listar_eventos(servico, inicio, fim)
    except ValueError as erro:
        raise HTTPException(status_code=422, detail=str(erro)) from erro
    except HttpError as erro:
        return _envelope_erro("eventos_nao_listados", "HttpError", f"O Google recusou a consulta: {erro.reason}")
    eventos = [
        _converter_inicio_fim(evento_resumido(bruto))
        for bruto in brutos
        if bruto.get("status") != "cancelled"
    ]
    return _envelope_sucesso("eventos_listados", {"eventos": eventos})


@router.get("/calendar/events/{id_evento}")
def obter(id_evento: str) -> dict:
    servico = _servico()
    try:
        bruto = obter_evento(servico, id_evento)
    except HttpError as erro:
        if getattr(erro.resp, "status", None) in (404, 410):
            raise HTTPException(status_code=404, detail="Agendamento não encontrado.") from erro
        return _envelope_erro("evento_nao_encontrado", "HttpError", str(erro.reason))
    if bruto.get("status") == "cancelled":
        raise HTTPException(status_code=404, detail="Agendamento não encontrado.")
    return _envelope_sucesso("evento_obtido", {"evento": _converter_inicio_fim(evento_resumido(bruto))})


@router.post("/calendar/events")
def criar(evento: EventoEscrita) -> dict:
    _servico()  # garante o login (e erro 503 claro) antes de chamar o agente
    entrada = evento.model_dump(exclude_none=True)
    # Strings vazias do formulário não viram campos no Google.
    entrada = {chave: valor for chave, valor in entrada.items() if valor != ""}
    resposta = AgenteCriar().executar_json(entrada)
    if resposta["status"] == "sucesso":
        dados_evento = resposta["dados"]["evento"]
        dados_evento.setdefault("descricao", evento.descricao or "")
        dados_evento.setdefault("local", evento.local or "")
    else:
        resposta["erro"]["mensagem"] = _mensagem_amigavel(resposta["erro"]["mensagem"])
    return resposta


@router.put("/calendar/events/{id_evento}")
def editar(id_evento: str, evento: EventoEscrita) -> dict:
    servico = _servico()
    entrada = evento.model_dump(exclude={"meta"})
    entrada["id"] = id_evento
    # Campos de texto vazios limpam o valor no Google (o formulário envia tudo).
    entrada["descricao"] = entrada.get("descricao") or ""
    entrada["local"] = entrada.get("local") or ""
    resposta = AgenteEditar(servico=servico).executar_json(entrada)
    if resposta["status"] == "sucesso":
        _converter_inicio_fim(resposta["dados"]["evento"])
    else:
        resposta["erro"]["mensagem"] = _mensagem_amigavel(resposta["erro"]["mensagem"])
    return resposta


@router.delete("/calendar/events/{id_evento}")
def excluir(id_evento: str) -> dict:
    servico = _servico()
    resposta = AgenteExcluir(servico=servico).executar_json({"id": id_evento})
    if resposta.get("status") == "sucesso":
        # A sessão apagada deixa de contar no total do projeto.
        try:
            remover_eventos([id_evento])
        except Exception as erro:
            print(f"Não consegui tirar o evento excluído do banco local: {erro}")
    return resposta


# Um agendamento cabe em um dia: mais que isso é erro de digitação.
TEMPO_GASTO_MAXIMO_MINUTOS = 24 * 60


class ConcluirRequest(BaseModel):
    tempo_gasto_minutos: StrictInt = Field(ge=1, le=TEMPO_GASTO_MAXIMO_MINUTOS)


@router.post("/calendar/events/{id_evento}/concluir")
def concluir(id_evento: str, corpo: ConcluirRequest, request: Request) -> dict:
    """Marca uma etapa do plano como concluída, com o tempo que o estudante gastou.

    O evento continua na agenda. O tempo informado também entra na média de
    minutos por story point.
    """
    servico = _servico()
    try:
        bruto = obter_evento(servico, id_evento)
        if bruto.get("status") == "cancelled":
            raise HTTPException(status_code=404, detail="Agendamento não encontrado.")
        if not e_tarefa_do_plano(bruto):
            return _envelope_erro(
                "tarefa_nao_concluida", "NaoEhTarefa",
                "Só as etapas de um plano podem ser marcadas como concluídas.",
            )
        if tarefa_concluida(bruto):
            # Repetir contaria o tempo duas vezes na média.
            return _envelope_erro(
                "tarefa_nao_concluida", "JaConcluida", "Esta tarefa já foi concluída.",
            )
        atualizado = atualizar_evento(
            servico, id_evento, alteracao_de_conclusao(bruto, corpo.tempo_gasto_minutos)
        )
    except HttpError as erro:
        if getattr(erro.resp, "status", None) in (404, 410):
            raise HTTPException(status_code=404, detail="Agendamento não encontrado.") from erro
        return _envelope_erro("tarefa_nao_concluida", "HttpError", str(erro.reason))
    _registrar_tempo_real(request, id_evento, bruto, corpo.tempo_gasto_minutos)
    evento = _converter_inicio_fim(evento_resumido(atualizado))
    return _envelope_sucesso(
        "tarefa_concluida",
        {"evento": evento, "conquista": _conquista(id_evento, _projeto_do_evento(bruto), servico)},
    )


def _projeto_do_evento(evento: dict) -> str | None:
    """Projeto gravado no próprio evento do Google (extendedProperties.private)."""
    privado = (evento.get("extendedProperties") or {}).get("private") or {}
    projeto_id = privado.get("projeto_id")
    return projeto_id if isinstance(projeto_id, str) and projeto_id else None


def _conquista(id_evento: str, projeto_id: str | None = None, servico=None) -> dict:
    """O que a tela de parabéns mostra: story points da etapa e progresso do projeto.

    Com o código do projeto no evento, o progresso vem do Google Agenda: as
    sessões com esse código e quantas estão concluídas, quem quer que as tenha
    concluído e em qualquer máquina. Sem o código (planos antigos) ou se o
    Google falhar, vale o banco local. Uma falha aqui não desfaz a conclusão: a
    tela só mostra menos.
    """
    conquista: dict[str, Any] = {"story_points": None, "progresso": None}
    try:
        conquista["story_points"] = buscar_storypoints_evento(id_evento)
        conquista["progresso"] = registrar_conclusao(
            id_evento, datetime.now(config.FUSO).isoformat(), projeto_id
        )
    except Exception as erro:
        print(f"Não consegui calcular o progresso do projeto: {erro}")
    if projeto_id and servico is not None:
        progresso = _progresso_no_google(servico, projeto_id, id_evento)
        if progresso is not None:
            conquista["progresso"] = progresso
    return conquista


def _progresso_no_google(servico, projeto_id: str, id_evento: str) -> dict | None:
    """Conta no Google as sessões do projeto e quantas já foram concluídas."""
    try:
        sessoes = [
            evento for evento in listar_eventos_do_projeto(servico, projeto_id)
            if evento.get("status") != "cancelled"
        ]
    except Exception as erro:
        print(f"Não consegui consultar as sessões do projeto no Google: {erro}")
        return None
    if not sessoes:
        return None
    # A sessão desta conclusão conta como feita mesmo que o Google ainda não a
    # devolva atualizada.
    concluidas = sum(
        1 for evento in sessoes if evento.get("id") == id_evento or tarefa_concluida(evento)
    )
    total = len(sessoes)
    if all(evento.get("id") != id_evento for evento in sessoes):
        concluidas, total = concluidas + 1, total + 1
    return {"concluidas": concluidas, "total": total}


def _texto_do_evento(evento: dict) -> str:
    titulo = (evento.get("summary") or "").removeprefix("[Destrava]").strip()
    descricao = (evento.get("description") or "").strip()
    partes = [p for p in (titulo, descricao) if p]
    return ". ".join(partes)


def _registrar_amostra_especializada(id_evento: str, evento: dict, minutos: int, fracao: float | None) -> None:
    """Alimenta o dataset individual do usuário e dispara fine-tuning automático."""
    import sys
    registrar_e_atualizar_modelo_usuario = sys.modules[__name__].registrar_e_atualizar_modelo_usuario

    email = perfil.email_ativo()
    if not email or not fracao or fracao <= 0:
        return
    try:
        minutos_por_sp = max(1, int(pomodoro.MINUTOS_POR_STORY_POINT))
        story_points_reais = max(1, min(30, round((minutos / fracao) / minutos_por_sp)))
        contexto = buscar_contexto_evento(id_evento) or {}
        texto = (contexto.get("texto_tarefa") or "").strip() or _texto_do_evento(evento)
        if not texto:
            return
        privado = (evento.get("extendedProperties") or {}).get("private") or {}
        projeto_id = (contexto.get("projeto_id") or _projeto_do_evento(evento)
                      or privado.get("meta") or id_evento)
        registrar_e_atualizar_modelo_usuario(
            email=email,
            texto=texto,
            story_points=story_points_reais,
            projeto_id=str(projeto_id),
            evento_id=id_evento,
        )
    except Exception as erro:
        print(f"Não consegui atualizar o modelo especializado do usuário: {erro}")


def _registrar_amostra_global(id_evento: str, evento: dict, minutos: int, fracao: float | None) -> None:
    """Alimenta o dataset global (o treino do modelo global continua manual)."""
    import sys
    registrar_e_atualizar_global = sys.modules[__name__].registrar_e_atualizar_global

    if not fracao or fracao <= 0:
        return
    try:
        minutos_por_sp = max(1, int(pomodoro.MINUTOS_POR_STORY_POINT))
        story_points_reais = max(1, min(30, round((minutos / fracao) / minutos_por_sp)))
        contexto = buscar_contexto_evento(id_evento) or {}
        texto = (contexto.get("texto_tarefa") or "").strip() or _texto_do_evento(evento)
        if not texto:
            return
        registrar_e_atualizar_global(
            texto=texto,
            story_points=story_points_reais,
        )
    except Exception as erro:
        print(f"Não consegui atualizar o modelo global: {erro}")


def _registrar_tempo_real(request: Request, id_evento: str, evento: dict, minutos: int) -> None:
    """Leva o tempo informado para a média de minutos por story point.

    Sem story points guardados (ou sem saber o tamanho da parte) nada é
    registrado. Uma falha aqui não desfaz a conclusão, que já está na agenda.
    """
    fracao = fracao_do_trabalho(evento)
    _registrar_amostra_especializada(id_evento, evento, minutos, fracao)
    _registrar_amostra_global(id_evento, evento, minutos, fracao)
    _registrar_monitoramento_etapa(id_evento, minutos, fracao)
    registrar = getattr(request.app.state, "registrar_observacao", None)
    if registrar is None:
        return
    try:
        story_points = buscar_storypoints_evento(id_evento)
        if story_points and story_points > 0 and fracao:
            registrar(minutos / (story_points * fracao))
    except Exception as erro:
        print(f"Não consegui registrar o tempo gasto no histórico: {erro}")


def _registrar_monitoramento_etapa(
    id_evento: str, minutos: int, fracao: float | None
) -> None:
    """Registra a previsão e o resultado real sem afetar a conclusão da etapa."""
    story_points_previstos = None
    story_points_reais = None
    try:
        story_points_previstos = buscar_storypoints_evento(id_evento)
    except Exception as erro:
        print(f"Não consegui consultar os story points previstos da etapa: {erro}")

    if fracao and fracao > 0:
        try:
            minutos_por_sp = max(1, int(pomodoro.MINUTOS_POR_STORY_POINT))
            story_points_reais = max(1, min(30, round((minutos / fracao) / minutos_por_sp)))
        except Exception as erro:
            print(f"Não consegui calcular os story points reais da etapa: {erro}")

    try:
        from mlops.tracking import registrar_metricas_etapa

        registrar_metricas_etapa(story_points_previstos, story_points_reais)
    except Exception as erro:
        print(f"Não consegui registrar as métricas da etapa no MLflow: {erro}")


def _mensagem_amigavel(mensagem: str) -> str:
    """Erros de validação do pydantic chegam longos: deixa só as frases úteis."""
    if "validation error" not in mensagem:
        return mensagem
    frases = [
        linha.strip().removeprefix("Value error, ").split(" [type=")[0]
        for linha in mensagem.splitlines()
        if linha.strip().startswith("Value error,") or "[type=" in linha
    ]
    return " ".join(dict.fromkeys(f for f in frases if f)) or mensagem


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------


class SessaoRequest(BaseModel):
    consent: dict[str, Any] = {}
    scopes: list[str] = []


@router.post("/auth/google/session")
def entrar(corpo: SessaoRequest) -> dict:
    servico = _servico()  # abre o navegador para autorizar na primeira vez
    try:
        agenda = servico.calendarList().get(calendarId="primary").execute()
    except HttpError as erro:
        raise HTTPException(status_code=503, detail=f"O Google recusou o acesso: {erro.reason}") from erro

    email = agenda.get("id", "")
    nome = agenda.get("summaryOverride") or agenda.get("summary") or email.split("@")[0]
    if nome == email:
        nome = email.split("@")[0]

    # Guarda o que o usuário aceitou no modal, junto com a sessão.
    registro = {"email": email, "consent": corpo.consent, "registrado_em": datetime.now(config.FUSO).isoformat()}
    ARQUIVO_CONSENTIMENTO.write_text(json.dumps(registro, ensure_ascii=False, indent=2), encoding="utf-8")
    # Sono e calibração desta conta passam a valer para a agenda e os story points.
    perfil.ativar_conta(email)

    return {
        "user": {"id": email, "name": nome, "email": email},
        "grantedScopes": ["openid", "email", "profile", config.ESCOPO_CALENDARIO],
    }


@router.post("/auth/logout", status_code=204)
def sair() -> Response:
    # O token do Google continua salvo (token_calendar.json) para o próximo login.
    return Response(status_code=204)
