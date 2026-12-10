"""Supervisor do Destrava: interpreta, valida, coordena e solicita confirmação.
"""

from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable, Literal
import re
import uuid
import unicodedata

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from destrava.tools.criar import AgenteCriar
from destrava.tools.editar import AgenteEditar, PedidoEdicao
from destrava.tools.excluir import AgenteExcluir
from destrava.agents.planejador import PedidoNaoEntendido
from destrava.tools.visualizar import AgenteVisualizar
from destrava.core import config, horarios_fixos
from destrava.core.intencao import classificar_confirmacao, consulta_agenda, pede_projeto
from destrava.core.llm_client import ErroLLM, extrair_json, perguntar
from destrava.core.models import Bloco, PedidoCriacao, PedidoVisualizacao
from destrava.core.horario import tem_numero_negativo
from destrava.core.prazo import interpretar_prazo
from destrava.core.dependencias import com_lista_de_dependencias, validar_dependencias
from destrava.core.encaixe_pomodoro import encaixar_tarefas_pomodoro, SemEspacoPomodoro, calcular_deficit_minimo, periodo_acordado
from destrava.prompts.supervisor import PROMPT_SUPERVISOR
from destrava.core.agenda_engine import (
    bloco_bloqueia,
    calcular_livres_com_excecoes
)

class InterpretacaoSupervisor(BaseModel):
    acao: Literal["visualizar", "criar", "editar", "excluir", "planejar", "esclarecer", "fora_escopo"]
    dados: dict | None = None
    pergunta: str | None = None


class TarefaPlanejador(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    etapa: int = Field(ge=0)
    titulo: str = Field(min_length=1)
    # Campos que o Planejador também devolve (POST /projetos). São opcionais:
    # o encaixe na agenda usa só etapa e título.
    objetivo: str | None = None
    entregaveis: str | None = None
    demonstracao: str | None = None
    # Etapas que precisam terminar antes desta (o usuário edita no card do plano).
    dependencias: list[int] | None = None
    # Formato antigo (uma etapa, 0 = nenhuma): convertido para "dependencias".
    dependencia: int | None = None
    story_points: int | None = None
    # Devolvido pelo POST /projetos (story_points x 60); o encaixe recalcula.
    tempo_estimado_minutos: int | float | None = None


class RespostaPlanejador(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tarefas: list[TarefaPlanejador] = Field(min_length=1)


def _formatar_horarios(resposta: dict) -> str:
    dados = resposta["dados"]
    livres = dados["livres"]
    if not livres:
        minimo = round(config.DURACAO_MINIMA_LIVRE.total_seconds() / 60)
        return f"Não encontrei horários livres (de pelo menos {minimo} min) no período consultado."

    minutos = round(float(dados["total_minutos_livres"]))
    horas, resto = divmod(minutos, 60)
    linhas = [f"Você tem {horas}h{resto:02d}min livres no período consultado:"]
    for bloco in livres:
        inicio = datetime.fromisoformat(bloco["inicio"])
        fim = datetime.fromisoformat(bloco["fim"])
        if inicio.date() == fim.date():
            linhas.append(f"- {inicio:%d/%m}, das {inicio:%H:%M} às {fim:%H:%M}")
        else:
            linhas.append(f"- {inicio:%d/%m %H:%M} até {fim:%d/%m %H:%M}")
    return "\n".join(linhas)


def _formatar_eventos(
    resposta: dict, fixos: list[dict] | None = None
) -> tuple[str, list[dict]]:
    """Eventos do Google e, junto, os horários fixos do Destrava no período.

    Os horários fixos (aula, trabalho...) não estão no Google Agenda: entram na
    lista marcados como "horário fixo", em ordem de início com os eventos.
    Returns: (mensagem, eventos do Google).
    """
    fixos = fixos or []
    dados = resposta.get("dados")
    ocupados = dados.get("ocupados") if isinstance(dados, dict) else None
    if not isinstance(ocupados, list):
        raise ValueError("O Visualizar não retornou uma lista válida de eventos.")

    eventos = [
        evento for evento in ocupados
        if isinstance(evento, dict) and evento.get("tipo") in ("evento", "dia_inteiro")
    ]
    if not eventos and not fixos:
        return "Não encontrei eventos marcados no período consultado.", []

    linhas = ["Seus eventos marcados no período:" if eventos
              else "Não há eventos no Google Agenda nesse período, mas você tem horários fixos:"]
    itens = sorted(
        eventos + fixos,
        key=lambda item: datetime.fromisoformat(item["inicio"]).astimezone(config.FUSO),
    )
    for evento in itens:
        inicio = datetime.fromisoformat(evento["inicio"]).astimezone(config.FUSO)
        fim = datetime.fromisoformat(evento["fim"]).astimezone(config.FUSO)
        titulo = evento.get("titulo") or "Evento sem título"
        if evento.get("fixo"):
            titulo = f"{titulo} (horário fixo)"
        if evento.get("tipo") == "dia_inteiro":
            horario = "dia inteiro"
        elif inicio.date() == fim.date():
            horario = f"das {inicio:%H:%M} às {fim:%H:%M}"
        else:
            horario = f"{inicio:%d/%m %H:%M} até {fim:%d/%m %H:%M}"
        linhas.append(f"- {titulo}: {inicio:%d/%m/%Y}, {horario}")
    return "\n".join(linhas), eventos


def _formatar_conflitos(resposta: dict) -> tuple[str, list[dict]]:
    dados = resposta.get("dados")
    if not isinstance(dados, dict):
        raise ValueError("O Visualizar não retornou dados válidos.")
    conflitos = dados.get("conflitos")
    ocupados = dados.get("ocupados")
    if not isinstance(conflitos, list) or not isinstance(ocupados, list):
        raise ValueError("O Visualizar não retornou conflitos e eventos válidos.")

    eventos_por_id = {
        evento["id"]: evento
        for evento in ocupados
        if isinstance(evento, dict)
        and evento.get("tipo") in ("evento", "dia_inteiro")
        and isinstance(evento.get("id"), str)
    }
    if not conflitos:
        return "Não encontrei eventos em conflito no período consultado.", []

    linhas = ["Eventos em conflito no período:"]
    conflitos_formatados = []
    for conflito in conflitos:
        if not isinstance(conflito, dict):
            raise ValueError("O Visualizar retornou um conflito inválido.")
        ids = conflito.get("ids_eventos")
        if not isinstance(ids, list) or len(ids) < 2:
            raise ValueError("O Visualizar retornou IDs de conflito inválidos.")

        envolvidos = []
        for id_evento in ids:
            evento = eventos_por_id.get(id_evento)
            if evento is None:
                raise ValueError("Não foi possível identificar todos os eventos em conflito.")
            envolvidos.append(evento)

        inicio = datetime.fromisoformat(conflito["inicio_sobreposicao"])
        fim = datetime.fromisoformat(conflito["fim_sobreposicao"])
        nomes = " e ".join(evento.get("titulo") or "Evento sem título" for evento in envolvidos)
        if inicio.date() == fim.date():
            intervalo = f"{inicio:%d/%m/%Y}, das {inicio:%H:%M} às {fim:%H:%M}"
        else:
            intervalo = f"{inicio:%d/%m/%Y %H:%M} até {fim:%d/%m/%Y %H:%M}"
        linhas.append(f"- {nomes}: sobreposição {intervalo}")
        conflitos_formatados.append({
            "inicio_sobreposicao": inicio.isoformat(),
            "fim_sobreposicao": fim.isoformat(),
            "eventos": envolvidos,
        })
    return "\n".join(linhas), conflitos_formatados


def _normalizar(texto: str) -> str:
    """Apenas para identificar datas/horários escritos pelo estudante."""
    letras = unicodedata.normalize("NFD", texto.casefold())
    return "".join(c for c in letras if unicodedata.category(c) != "Mn")


def _normalizar_escopo_exclusao(escopo: str | None) -> str | None:
    if not isinstance(escopo, str):
        return None
    valor = _normalizar(escopo.strip())
    return {
        "ocorrencia": "ocorrencia",
        "uma_ocorrencia": "ocorrencia",
        "somente_esta": "ocorrencia",
        "so_esta": "ocorrencia",
        "todas": "todas",
        "todas_as_ocorrencias": "todas",
        "serie_inteira": "todas",
        "esta_e_seguintes": "esta_e_seguintes",
        "esta_e_as_seguintes": "esta_e_seguintes",
        "a_partir_de": "esta_e_seguintes",
    }.get(valor.replace(" ", "_"))


def _interpretar_escopo_exclusao(pedido: str) -> str | None:
    texto = _normalizar(pedido)
    if re.search(r"\b(?:esta|essa)\s+e\s+(?:as?\s+)?(?:seguintes|proximas)\b", texto):
        return "esta_e_seguintes"
    if re.search(
        r"\ba partir (?:de|desta|dessa)\b|"
        r"\b(?:desta|dessa)\s+(?:data\s+)?em diante\b",
        texto,
    ):
        return "esta_e_seguintes"
    if re.search(
        r"\b(?:todas?\s+(?:as?\s+)?ocorrencias|todas?\s+(?:as?\s+)?"
        r"(?:instancias|repeticoes)|serie\s+(?:inteira|toda)|"
        r"toda\s+a\s+serie|a\s+serie)\b",
        texto,
    ):
        return "todas"
    if re.search(
        r"\b(?:so|somente|apenas)\s+(?:(?:a\s+)?(?:esta|essa)\s+)?"
        r"(?:ocorrencia|instancia)\b|"
        r"\b(?:uma|unica)\s+(?:ocorrencia|instancia)\b",
        texto,
    ):
        return "ocorrencia"
    return _normalizar_escopo_exclusao(pedido)


def _item_nao_encontrado(item: dict, erro: dict) -> dict:
    """Evento de um lote que não foi localizado (ou ficou ambíguo), para avisar o usuário."""
    titulo = str(item.get("titulo_evento") or "Evento").strip() or "Evento"
    data = str(item.get("data_evento") or "")
    try:
        quando = date.fromisoformat(data).strftime("%d/%m")
    except ValueError:
        quando = data
    hora = item.get("hora_evento")
    if isinstance(hora, str) and hora:
        quando = f"{quando} às {hora}" if quando else hora
    mensagem = str(erro.get("mensagem") or "")
    if mensagem.startswith("Não encontrei"):
        motivo = "não encontrado nessa data"
    elif mensagem.startswith("Encontrei mais de um"):
        motivo = "há mais de um evento com esse título; informe o horário"
    else:
        motivo = mensagem or "não foi possível localizar"
    return {"titulo": titulo, "quando": quando, "motivo": motivo}


def _texto_nao_encontrados(itens: list[dict]) -> str:
    """'Plantão de dúvidas (15/12): não encontrado nessa data; …'"""
    return "; ".join(
        f"{item['titulo']} ({item['quando']}): {item['motivo']}" if item.get("quando")
        else f"{item['titulo']}: {item['motivo']}"
        for item in itens
    )


OPCOES_DE_ESCOPO = ["Só esta ocorrência", "Todas as ocorrências", "Esta e as seguintes"]
_TEXTO_DO_ESCOPO = {
    "ocorrencia": "somente esta ocorrência",
    "todas": "todas as ocorrências da série",
    "esta_e_seguintes": "esta ocorrência e as seguintes",
}


def _pergunta_de_escopo(acao: str, titulo: str | None = None, lote: bool = False) -> dict:
    """Botões de escopo de um evento recorrente: os mesmos na edição e na exclusão."""
    verbo = "editar" if acao == "editar" else "excluir"
    if lote:
        mensagem = (f"Encontrei eventos recorrentes no lote. Quais ocorrências deseja {verbo}?")
    else:
        mensagem = (f"'{titulo}' faz parte de uma série recorrente. "
                    f"Quais ocorrências você quer {verbo}?")
    return {"status": "esclarecimento", "acao": "esclarecer",
            "mensagem": mensagem, "quick_replies": list(OPCOES_DE_ESCOPO)}


def _aplicar_escopo_edicao(entrada: dict, evento: dict, escopo: str) -> str | None:
    """Ajusta a entrada do Editar ao escopo escolhido. Returns: mensagem de erro ou None.

    ocorrencia: o ID da ocorrência. todas / esta_e_seguintes: o ID da série,
    com o início e o fim da ocorrência escolhida (para deslocar a série) e, em
    esta_e_seguintes, o início original (onde a série antiga termina).
    """
    entrada["escopo"] = escopo
    if escopo == "ocorrencia":
        if "recurrence" in entrada:
            return ("A recorrência vale para a série: escolha 'Todas as ocorrências' "
                    "ou 'Esta e as seguintes' para mudar a regra.")
        return None
    serie = evento.get("recurring_event_id")
    if not isinstance(serie, str) or not serie:
        return "Não consegui identificar a série recorrente. Nenhuma alteração foi feita."
    entrada["id"] = serie
    entrada["inicio_ocorrencia"] = evento["inicio"]
    entrada["fim_ocorrencia"] = evento["fim"]
    if escopo == "esta_e_seguintes":
        original = evento.get("original_start_time")
        if not isinstance(original, str) or not original:
            return ("Não consegui identificar o início original desta ocorrência. "
                    "Nenhuma alteração foi feita.")
        entrada["inicio_original"] = original
    return None


def _remover_escopo_da_pergunta_de_exclusao(mensagem: str) -> str:
    pergunta = re.sub(
        r"\s*,?\s*(?:e\s+)?(?:qual|que)\s+(?:o\s+)?escopo\s+"
        r"de\s+exclus[aã]o\b.*?(?=[.!?]|$)",
        "",
        mensagem,
        flags=re.IGNORECASE,
    )
    pergunta = pergunta.rstrip(" ,;:")
    return f"{pergunta}." if pergunta else "Informe o título e a data do evento que deseja excluir."


_PEDIDO_RECORRENCIA = re.compile(
    r"\b(?:recorrent\w*|repet\w*|diari\w*|semanal\w*|mensal\w*|"
    r"quinzen\w*|bimestral\w*|trimestr\w*|anual\w*|a cada\b|"
    r"todos?\s+(?:os?\s+)?dias?|todas?\s+(?:as?\s+)?semanas?|"
    r"todos?\s+(?:os?\s+)?mes(?:es)?|todos?\s+(?:os?\s+)?trimestres?|"
    r"todos?\s+(?:os?\s+)?anos?|todos?\s+(?:primeiro|primeira|ultimo|ultima)\b|"
    r"cada\s+(?:(?:\d+|um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez)\s+)?"
    r"(?:dia|dias|semana|semanas|mes|meses|trimestre|trimestres|ano|anos)|"
    r"(?:\d+|um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez)"
    r"\s+vez(?:es)?\s+por\s+(?:dia|dias|semana|semanas|mes|meses)|"
    r"semana\s+sim|"
    r"(?:todos?\s+(?:os?\s+)?|todas?\s+(?:as?\s+)?|cada\s+)"
    r"(?:segunda|seg|terca|ter|quarta|qua|quinta|qui|"
    r"sexta|sex|sabado|sab|domingo|dom))\b"
)
_NUMEROS_INTERVALO = {
    "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4,
    "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10,
}
_DIAS_RRULE = (
    (r"\b(?:segunda(?:s)?(?:[- ]feira)?|seg)\b", "MO", "seg"),
    (r"\b(?:terca(?:s)?(?:[- ]feira)?|ter)\b", "TU", "ter"),
    (r"\b(?:quarta(?:s)?(?:[- ]feira)?|qua)\b", "WE", "qua"),
    (r"\b(?:quinta(?:s)?(?:[- ]feira)?|qui)\b", "TH", "qui"),
    (r"\b(?:sexta(?:s)?(?:[- ]feira)?|sex)\b", "FR", "sex"),
    (r"\b(?:sabado(?:s)?|sab)\b", "SA", "sáb"),
    (r"\b(?:domingo(?:s)?|dom)\b", "SU", "dom"),
)
_MESES = {
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4,
    "maio": 5, "junho": 6, "julho": 7, "agosto": 8,
    "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
}


def _duracao_diaria_em_dias(texto: str) -> int | None:
    """Converte uma duração diária de dias/semanas para um número de dias."""
    duracao = re.search(
        r"\b(?:por|durante|pelos?\s+proximos?|nos?\s+proximos?)\s+"
        r"(\d+|um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez)\s+"
        r"(dias?|semanas?)\b",
        _normalizar(texto),
    )
    if not duracao:
        return None
    quantidade = (
        int(duracao.group(1))
        if duracao.group(1).isdigit()
        else _NUMEROS_INTERVALO[duracao.group(1)]
    )
    return quantidade * (7 if duracao.group(2).startswith("semana") else 1)


_PECA_DATA_FINAL = (
    "Para limitar a recorrência, informe uma data final específica "
    "(por exemplo, 'até 31/03/2027')."
)


def _duracao_sem_data_final(texto_normalizado: str) -> bool:
    """O pedido limita a série por duração ("por 3 semanas") em vez de uma data."""
    return bool(re.search(
        r"\b(?:por|durante|pelos?\s+proximos?|nos?\s+proximos?)\s+"
        r"(?:\d+|um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez)\s+"
        r"(?:dias?|semanas?|meses?|anos?|trimestres?|ocorrencias?|vezes)\b",
        texto_normalizado,
    ))


def _data_limite_recurrencia(
    texto: str, data_inicio: date, permitir_duracao_diaria: bool = False
) -> tuple[date | None, str | None]:
    """Interpreta o limite explícito ou a duração de uma recorrência diária."""
    normalizado = _normalizar(texto)
    limite = re.search(r"\bate\b(.*)$", normalizado)
    if limite is None:
        if permitir_duracao_diaria:
            dias = _duracao_diaria_em_dias(normalizado)
            if dias is not None:
                if dias < 1:
                    return None, "A duração da recorrência deve ser maior que zero."
                return data_inicio + timedelta(days=dias - 1), None
        return None, None

    trecho = limite.group(1)
    encontrado: date | None = None
    fim_do_mes = re.search(
        r"\b(?:final|fim)\s+(?:do|deste)\s+mes\b|\bultimo\s+dia\s+(?:do|deste)\s+mes\b",
        trecho,
    )
    if fim_do_mes:
        ano, mes = data_inicio.year, data_inicio.month
        if re.search(r"\bproxim[oa]\s+mes\b", trecho):
            mes += 1
            if mes > 12:
                mes, ano = 1, ano + 1
        encontrado = date(ano, mes, monthrange(ano, mes)[1])

    iso = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", trecho)
    brasileiro = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", trecho)
    por_extenso = re.search(
        r"\b(\d{1,2})\s+de\s+(" + "|".join(_MESES) + r")(?:\s+de\s+(\d{4}))?\b",
        trecho,
    )
    try:
        if encontrado is None:
            if iso:
                encontrado = date(*(int(parte) for parte in iso.groups()))
            elif brasileiro:
                dia, mes = (int(brasileiro.group(i)) for i in (1, 2))
                ano = int(brasileiro.group(3)) if brasileiro.group(3) else data_inicio.year
                if ano < 100:
                    ano += 2000
                encontrado = date(ano, mes, dia)
            elif por_extenso:
                dia = int(por_extenso.group(1))
                mes = _MESES[por_extenso.group(2)]
                ano = int(por_extenso.group(3)) if por_extenso.group(3) else data_inicio.year
                encontrado = date(ano, mes, dia)
    except ValueError:
        return None, "A data final da recorrência não existe. Informe uma data válida."

    if encontrado is None:
        return None, "Informe uma data final válida depois de 'até' (por exemplo, 31/03/2027)."

    ano_explicito = bool(iso or (brasileiro and brasileiro.group(3)) or (por_extenso and por_extenso.group(3)))
    if not ano_explicito and encontrado < data_inicio:
        try:
            encontrado = encontrado.replace(year=encontrado.year + 1)
        except ValueError:
            return None, "A data final da recorrência não existe. Informe uma data válida."
    if encontrado < data_inicio:
        return None, "A data final da recorrência deve ser igual ou posterior ao início do evento."
    return encontrado, None


def _data_inicio_recurrencia(
    texto: str, agora: datetime
) -> tuple[date | None, str | None]:
    """Data inicial pedida, ou hoje quando uma recorrência não a especifica."""
    normalizado = _normalizar(texto)
    antes_do_limite = re.split(r"\bate\b", normalizado, maxsplit=1)[0]
    tem_data_inicial = bool(
        re.search(
            r"\b(?:hoje|amanha|depois de amanha)\b|"
            r"(?<!\d)(?:\d{1,2}/\d{1,2}(?:/\d{2,4})?|\d{4}-\d{2}-\d{2})(?!\d)|"
            r"\b\d{1,2}\s+de\s+(?:" + "|".join(_MESES) + r")\b",
            antes_do_limite,
        )
    )
    if re.search(r"\b(?:a partir de|desde|comecando(?: em)?|iniciando(?: em)?)\b", antes_do_limite):
        tem_data_inicial = True
    if not tem_data_inicial:
        return agora.date(), None
    data_extenso = re.search(
        r"\b(\d{1,2})\s+de\s+(" + "|".join(_MESES) + r")(?:\s+de\s+(\d{4}))?\b",
        antes_do_limite,
    )
    if data_extenso:
        dia = int(data_extenso.group(1))
        mes = _MESES[data_extenso.group(2)]
        ano = int(data_extenso.group(3)) if data_extenso.group(3) else agora.year
        try:
            data = date(ano, mes, dia)
        except ValueError:
            return None, "A data inicial da recorrência não existe. Informe uma data válida."
        if not data_extenso.group(3) and data < agora.date():
            try:
                data = data.replace(year=data.year + 1)
            except ValueError:
                return None, "A data inicial da recorrência não existe. Informe uma data válida."
        return data, None
    data, erro = _data_do_pedido(antes_do_limite, agora)
    return data, erro


def _interpretar_recurrence(
    texto: str, inicio: datetime, fim: datetime
) -> tuple[list[str] | None, str | None, str | None]:
    """Gera uma RRULE a partir de recorrências diárias, semanais ou mensais."""
    normalizado = _normalizar(texto)
    pedido = _PEDIDO_RECORRENCIA.search(normalizado)
    if pedido is None:
        return None, None, None

    trecho = normalizado[pedido.start():]
    ate = re.search(r"\bate\b", trecho)
    agenda = trecho[:ate.start()] if ate else trecho
    ate_completo = re.search(r"\bate\b", normalizado)
    janela_recorrencia = normalizado[:ate_completo.start()] if ate_completo else normalizado
    if re.search(
        r"\bdias?\s+uteis\b|"
        r"\b(?:primeir[oa]|ultim[oa])\s+(?:dia|segunda|terca|quarta|quinta|sexta)\b|"
        r"\bsemana\s+sim\s*,?\s*semana\s+nao\b",
        normalizado,
    ):
        return None, None, (
            "Ainda não consigo representar essa regra de recorrência. "
            "Informe uma frequência diária, semanal ou mensal com dias/datas específicos."
        )
    intervalo = re.search(
        r"\bcada\s+(\d+|um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez)"
        r"\s+(dia|dias|semana|semanas|mes|meses)\b",
        normalizado,
    )

    diario = bool(re.search(
        r"\b(?:diari\w*|todos?\s+(?:os?\s+)?dias?|cada\s+dia|vez(?:es)?\s+por\s+dia)\b",
        agenda,
    ))
    semanal = bool(re.search(
        r"\b(?:semanal\w*|semanas?|vez(?:es)?\s+por\s+semana)\b", agenda
    ))
    if diario and _duracao_diaria_em_dias(agenda) is not None:
        semanal = False
    mensal = bool(re.search(r"\bmensal\w*|\bmes(?:es)?\b|vez(?:es)?\s+por\s+mes\b", agenda))

    if intervalo:
        unidade = intervalo.group(2)
        diario = unidade.startswith("dia")
        semanal = unidade.startswith("semana")
        mensal = unidade.startswith("mes")

    dia_mes = re.search(r"\bdia\s+(\d{1,2})\b", agenda)
    if dia_mes and (mensal or re.search(r"\b(?:todo|cada)\s+dia\b", agenda)):
        mensal = True
        diario = False

    dias_encontrados = [
        (regra, rotulo)
        for padrao, regra, rotulo in _DIAS_RRULE
        if re.search(padrao, agenda)
    ]
    if dias_encontrados:
        semanal = True
    dias = [
        (regra, rotulo)
        for padrao, regra, rotulo in _DIAS_RRULE
        if semanal and re.search(padrao, janela_recorrencia)
    ]

    frequencias = [diario, semanal, mensal]
    if sum(frequencias) != 1:
        return None, None, (
            "Não consegui identificar uma frequência diária, semanal ou mensal. "
            "Informe como o evento deve se repetir."
        )
    if re.search(r"\b(?:\d+|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez)"
                 r"\s+vez(?:es)?\s+por\s+(?:semana|mes)\b", agenda):
        return None, None, (
            "Para repetir mais de uma vez por semana ou mês, informe os dias ou as datas exatas."
        )

    if intervalo:
        passo = int(intervalo.group(1)) if intervalo.group(1).isdigit() else _NUMEROS_INTERVALO[intervalo.group(1)]
        if passo < 1:
            return None, None, "O intervalo da recorrência deve ser maior que zero."
    else:
        passo = 1

    if diario:
        frequencia = "DAILY"
        resumo_frequencia = "Todos os dias" if passo == 1 else f"A cada {passo} dias"
    elif semanal:
        frequencia = "WEEKLY"
        if not dias:
            dias = [(_DIAS_RRULE[inicio.weekday()][1], _DIAS_RRULE[inicio.weekday()][2])]
        if passo == 1:
            resumo_frequencia = "Toda " + " e ".join(rotulo for _, rotulo in dias)
        else:
            resumo_frequencia = (
                f"A cada {passo} semanas, " + " e ".join(rotulo for _, rotulo in dias)
            )
    else:
        frequencia = "MONTHLY"
        dia = int(dia_mes.group(1)) if dia_mes else inicio.day
        if not 1 <= dia <= 31:
            return None, None, "O dia do mês da recorrência deve estar entre 1 e 31."
        if inicio.day != dia:
            return None, None, (
                "A data inicial não coincide com o dia mensal pedido. "
                "Informe uma data inicial que corresponda à recorrência."
            )
        resumo_frequencia = (
            f"Todo dia {dia}" if passo == 1 else f"A cada {passo} meses, dia {dia}"
        )
    data_limite, erro_limite = _data_limite_recurrencia(
        texto, inicio.date(), permitir_duracao_diaria=diario
    )
    if erro_limite:
        return None, None, erro_limite
    if data_limite is None and _duracao_sem_data_final(agenda):
        return None, None, _PECA_DATA_FINAL

    partes = [f"FREQ={frequencia}"]
    if passo > 1:
        partes.append(f"INTERVAL={passo}")
    if semanal:
        partes.append("BYDAY=" + ",".join(regra for regra, _ in dias))
    if mensal:
        partes.append(f"BYMONTHDAY={dia}")
    hora_inicio = f"{inicio:%H}h" + (f"{inicio:%M}" if inicio.minute else "")
    hora_fim = f"{fim:%H}h" + (f"{fim:%M}" if fim.minute else "")
    resumo = (
        f"{resumo_frequencia}, {hora_inicio}–{hora_fim}"
    )
    if data_limite:
        ultimo_instante_local = (
            datetime.combine(data_limite + timedelta(days=1), time.min, tzinfo=config.FUSO)
            - timedelta(seconds=1)
        )
        ate_utc = ultimo_instante_local.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        partes.append(f"UNTIL={ate_utc}")
        sufixo_data = (
            data_limite.strftime("%d/%m")
            if data_limite.year == inicio.year
            else data_limite.strftime("%d/%m/%Y")
        )
        resumo += f", até {sufixo_data}"
    return ["RRULE:" + ";".join(partes)], resumo, None


def _primeiro_inicio_recurrencia_semanal(
    inicio: datetime, recurrence: list[str]
) -> datetime:
    """Alinha DTSTART ao primeiro dia listado na regra semanal."""
    dias_semana = {
        "MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6,
    }
    regra = next(
        (linha.partition(":")[2] for linha in recurrence if linha.startswith("RRULE:")),
        "",
    )
    componentes = dict(
        parte.split("=", 1) for parte in regra.split(";") if "=" in parte
    )
    if componentes.get("FREQ") != "WEEKLY" or not componentes.get("BYDAY"):
        return inicio
    dias = {
        dias_semana[codigo[-2:]]
        for codigo in componentes["BYDAY"].split(",")
        if codigo[-2:] in dias_semana
    }
    if not dias:
        return inicio
    deslocamento = min((dia - inicio.weekday()) % 7 for dia in dias)
    return inicio + timedelta(days=deslocamento)


def _primeiro_inicio_recurrencia_diaria_futura(
    inicio: datetime, fim: datetime, recurrence: list[str], agora: datetime
) -> tuple[datetime, datetime]:
    """Avança DTSTART até a próxima ocorrência diária quando o horário já passou."""
    inicio = inicio.replace(tzinfo=config.FUSO) if inicio.tzinfo is None else inicio.astimezone(config.FUSO)
    fim = fim.replace(tzinfo=config.FUSO) if fim.tzinfo is None else fim.astimezone(config.FUSO)
    agora = agora.replace(tzinfo=config.FUSO) if agora.tzinfo is None else agora.astimezone(config.FUSO)
    regra = next(
        (linha.partition(":")[2] for linha in recurrence if linha.startswith("RRULE:")),
        "",
    )
    componentes = dict(
        parte.split("=", 1) for parte in regra.split(";") if "=" in parte
    )
    if componentes.get("FREQ") != "DAILY" or inicio > agora:
        return inicio, fim
    try:
        intervalo = int(componentes.get("INTERVAL", "1"))
    except ValueError:
        return inicio, fim
    if intervalo < 1:
        return inicio, fim
    dias_passados = max(0, (agora.date() - inicio.date()).days)
    ciclos = dias_passados // intervalo + 1
    novo_inicio = inicio + timedelta(days=ciclos * intervalo)
    deslocamento = novo_inicio - inicio
    return novo_inicio, fim + deslocamento


def _componentes_rrule(recurrence: list[str]) -> dict[str, str]:
    regra = next(
        (linha.partition(":")[2] for linha in recurrence if linha.upper().startswith("RRULE:")),
        "",
    )
    return {
        chave.upper(): valor
        for chave, _, valor in (parte.partition("=") for parte in regra.split(";"))
        if chave and valor
    }


def _com_dia_mensal(recurrence: list[str], dia: int) -> list[str]:
    """Regra mensal sem BYMONTHDAY: fixa o dia pedido antes de mudar o início.

    Sem isso, mover o início para hoje mudaria também o dia do mês da série.
    """
    componentes = _componentes_rrule(recurrence)
    if componentes.get("FREQ", "").upper() != "MONTHLY" or "BYMONTHDAY" in componentes:
        return recurrence
    return [
        f"{linha};BYMONTHDAY={dia}" if linha.upper().startswith("RRULE:") else linha
        for linha in recurrence
    ]


def _primeiro_inicio_futuro(
    inicio: datetime, fim: datetime, recurrence: list[str], agora: datetime
) -> tuple[datetime, datetime]:
    """Leva o início de uma série semanal ou mensal à primeira ocorrência futura.

    Ex.: "todo dia 10 do mês das 9h às 10h" pedido em 08/12 começa em 10/12;
    "toda terça às 6h" pedido numa terça às 15h começa na terça seguinte.
    """
    componentes = _componentes_rrule(recurrence)
    frequencia = componentes.get("FREQ", "").upper()
    if frequencia == "WEEKLY" and componentes.get("BYDAY"):
        codigos = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
        dias = {codigos.index(codigo[-2:]) for codigo in componentes["BYDAY"].upper().split(",")
                if codigo[-2:] in codigos}
        coincide = lambda dia: dia.weekday() in dias  # noqa: E731
    elif frequencia == "MONTHLY":
        try:
            dias = {int(dia) for dia in componentes.get("BYMONTHDAY", str(inicio.day)).split(",")}
        except ValueError:
            return inicio, fim
        coincide = lambda dia: dia.day in dias  # noqa: E731
    else:
        return inicio, fim
    if not dias:
        return inicio, fim
    agora = agora.astimezone(inicio.tzinfo) if inicio.tzinfo else agora.replace(tzinfo=None)
    for avanco in range(0, 400):
        candidato = inicio + timedelta(days=avanco)
        if coincide(candidato.date()) and candidato > agora:
            return candidato, fim + timedelta(days=avanco)
    return inicio, fim


def _validar_e_resumir_recurrence(
    recurrence: list[str],
    inicio: datetime,
    fim: datetime,
    data_limite_solicitada: date | None = None,
) -> tuple[list[str] | None, str | None, str | None]:
    """Valida uma RRULE produzida pelo modelo e prepara o resumo da confirmação."""
    regras = [
        linha
        for linha in recurrence
        if linha.partition(":")[0].split(";")[0].upper() == "RRULE"
    ]
    if len(regras) != 1 or len(recurrence) != 1:
        return None, None, "Use uma única linha RRULE para descrever a recorrência solicitada."

    propriedade, separador, conteudo = regras[0].partition(":")
    if not separador:
        return None, None, "A regra de recorrência está incompleta."
    parametros_propriedade = propriedade.split(";")
    if len(parametros_propriedade) != 1:
        return None, None, "A regra de recorrência contém parâmetros não suportados."

    componentes: dict[str, str] = {}
    for componente in conteudo.split(";"):
        chave, separador, valor = componente.partition("=")
        chave = chave.upper()
        if not separador or not chave or not valor or chave in componentes:
            return None, None, "A regra de recorrência contém um campo inválido ou duplicado."
        componentes[chave] = valor

    campos_suportados = {"FREQ", "INTERVAL", "BYDAY", "BYMONTHDAY", "UNTIL", "COUNT"}
    if "COUNT" in componentes:
        try:
            quantidade = int(componentes["COUNT"])
        except ValueError:
            return None, None, "COUNT deve ser um número inteiro positivo."
        if quantidade < 1:
            return None, None, "COUNT deve ser um número inteiro positivo."
        if data_limite_solicitada is None:
            return None, None, "COUNT só é aceito quando o pedido informa a duração da recorrência."
        componentes.pop("COUNT")
    if set(componentes) - campos_suportados:
        return None, None, "A regra de recorrência contém campos ainda não suportados."
    frequencia = componentes.get("FREQ", "").upper()
    if frequencia not in {"DAILY", "WEEKLY", "MONTHLY"}:
        return None, None, "A frequência deve ser diária, semanal ou mensal."
    try:
        intervalo = int(componentes.get("INTERVAL", "1"))
    except ValueError:
        return None, None, "O intervalo da recorrência deve ser um número inteiro positivo."
    if intervalo < 1:
        return None, None, "O intervalo da recorrência deve ser um número inteiro positivo."

    nomes_dias = {
        "MO": "seg", "TU": "ter", "WE": "qua", "TH": "qui",
        "FR": "sex", "SA": "sáb", "SU": "dom",
    }
    dias: list[str] = []
    if frequencia == "WEEKLY":
        codigos = componentes.get("BYDAY")
        if codigos:
            if any(codigo not in nomes_dias for codigo in codigos.upper().split(",")):
                return None, None, "Os dias da recorrência semanal estão inválidos."
            dias_semana = list(dict.fromkeys(codigos.upper().split(",")))
        else:
            dias_semana = [_DIAS_RRULE[inicio.weekday()][1]]
        dias_semana.sort(key=("MO TU WE TH FR SA SU".split()).index)
        componentes["BYDAY"] = ",".join(dias_semana)
        dias = [nomes_dias[codigo] for codigo in dias_semana]
    elif "BYDAY" in componentes:
        return None, None, "BYDAY só pode ser usado em uma recorrência semanal."

    if frequencia == "MONTHLY":
        try:
            dias_mes = [int(dia) for dia in componentes.get("BYMONTHDAY", str(inicio.day)).split(",")]
        except ValueError:
            return None, None, "Os dias do mês da recorrência estão inválidos."
        if any(not 1 <= dia <= 31 for dia in dias_mes) or len(set(dias_mes)) != len(dias_mes):
            return None, None, "Os dias do mês da recorrência devem estar entre 1 e 31."
        if inicio.day not in dias_mes:
            return None, None, (
                "A data inicial não coincide com um dos dias mensais da recorrência."
            )
        componentes["BYMONTHDAY"] = ",".join(str(dia) for dia in dias_mes)
    elif "BYMONTHDAY" in componentes:
        return None, None, "BYMONTHDAY só pode ser usado em uma recorrência mensal."

    limite: date | None = None
    ate = componentes.get("UNTIL")
    if data_limite_solicitada is not None:
        limite = data_limite_solicitada
        ultimo_instante_local = (
            datetime.combine(limite + timedelta(days=1), time.min, tzinfo=config.FUSO)
            - timedelta(seconds=1)
        )
        ate = ultimo_instante_local.astimezone(timezone.utc).strftime(
            "%Y%m%dT%H%M%SZ"
        )
    elif ate:
        try:
            if re.fullmatch(r"\d{8}", ate):
                limite = datetime.strptime(ate, "%Y%m%d").date()
                ultimo_instante_local = (
                    datetime.combine(
                        limite + timedelta(days=1), time.min, tzinfo=config.FUSO
                    )
                    - timedelta(seconds=1)
                )
                ate = ultimo_instante_local.astimezone(timezone.utc).strftime(
                    "%Y%m%dT%H%M%SZ"
                )
            else:
                valor_iso = ate[:-1] + "+00:00" if ate.endswith("Z") else ate
                limite_data_hora = datetime.fromisoformat(
                    f"{ate[:4]}-{ate[4:6]}-{ate[6:8]}T"
                    f"{ate[9:11]}:{ate[11:13]}:{ate[13:15]}"
                    if re.fullmatch(r"\d{8}T\d{6}", ate)
                    else valor_iso
                )
                if limite_data_hora.tzinfo is None:
                    limite_data_hora = limite_data_hora.replace(tzinfo=config.FUSO)
                limite = limite_data_hora.astimezone(config.FUSO).date()
                ate = limite_data_hora.astimezone(timezone.utc).strftime(
                    "%Y%m%dT%H%M%SZ"
                )
        except ValueError:
            return None, None, "A data final da recorrência está em um formato inválido."
    if limite is not None and limite < inicio.date():
        return None, None, "A data final da recorrência é anterior ao início."
    if ate:
        componentes["FREQ"] = frequencia
        componentes["INTERVAL"] = str(intervalo)
        partes = [f"FREQ={frequencia}"]
        if intervalo > 1:
            partes.append(f"INTERVAL={intervalo}")
        if frequencia == "WEEKLY":
            partes.append(f"BYDAY={componentes['BYDAY']}")
        if frequencia == "MONTHLY":
            partes.append(f"BYMONTHDAY={componentes['BYMONTHDAY']}")
        partes.append(f"UNTIL={ate}")
        recurrence_validada = ["RRULE:" + ";".join(partes)]
    else:
        partes = [f"FREQ={frequencia}"]
        if intervalo > 1:
            partes.append(f"INTERVAL={intervalo}")
        if frequencia == "WEEKLY":
            partes.append(f"BYDAY={componentes['BYDAY']}")
        if frequencia == "MONTHLY":
            partes.append(f"BYMONTHDAY={componentes['BYMONTHDAY']}")
        recurrence_validada = ["RRULE:" + ";".join(partes)]

    if frequencia == "DAILY":
        nome_frequencia = (
            "Todos os dias" if intervalo == 1 else f"A cada {intervalo} dias"
        )
    elif frequencia == "WEEKLY":
        nome_frequencia = (
            "Toda " + " e ".join(dias)
            if intervalo == 1
            else f"A cada {intervalo} semanas, " + " e ".join(dias)
        )
    else:
        nome_frequencia = (
            f"Todo dia {componentes['BYMONTHDAY']}"
            if intervalo == 1
            else f"A cada {intervalo} meses, dia {componentes['BYMONTHDAY']}"
        )
    hora_inicio = f"{inicio:%H}h" + (f"{inicio:%M}" if inicio.minute else "")
    hora_fim = f"{fim:%H}h" + (f"{fim:%M}" if fim.minute else "")
    resumo = f"{nome_frequencia}, {hora_inicio}–{hora_fim}"
    if limite:
        resumo += f", até {limite:%d/%m/%Y}"
    return recurrence_validada, resumo, None


def _recurrence_da_configuracao_cartao(
    configuracao: dict, inicio: datetime, fim: datetime
) -> tuple[list[str] | None, str | None, str | None]:
    """Gera e valida a RRULE editada no cartão recorrente."""
    frequencia = configuracao.get("frequency")
    if frequencia not in {"DAILY", "WEEKLY", "MONTHLY"}:
        return None, None, "A frequência da recorrência é inválida."
    try:
        intervalo = int(configuracao.get("interval", 1))
    except (TypeError, ValueError):
        return None, None, "O intervalo da recorrência deve ser um número inteiro positivo."
    if intervalo < 1:
        return None, None, "O intervalo da recorrência deve ser um número inteiro positivo."

    partes = [f"FREQ={frequencia}"]
    if intervalo > 1:
        partes.append(f"INTERVAL={intervalo}")
    if frequencia == "WEEKLY":
        dias = configuracao.get("weekdays")
        if not isinstance(dias, list) or not dias:
            return None, None, "Selecione ao menos um dia da semana."
        codigos_validos = {"MO", "TU", "WE", "TH", "FR", "SA", "SU"}
        if any(dia not in codigos_validos for dia in dias):
            return None, None, "Os dias da semana selecionados são inválidos."
        if len(set(dias)) != len(dias):
            return None, None, "Os dias da semana selecionados estão duplicados."
        if _DIAS_RRULE[inicio.weekday()][1] not in dias:
            return None, None, "A data de início precisa coincidir com um dia da semana selecionado."
        partes.append(f"BYDAY={','.join(dias)}")
    elif configuracao.get("weekdays"):
        return None, None, "Dias da semana só podem ser selecionados em recorrências semanais."
    if frequencia == "MONTHLY":
        partes.append(f"BYMONTHDAY={inicio.day}")

    limite = configuracao.get("until")
    try:
        data_limite = date.fromisoformat(limite) if limite else None
    except (TypeError, ValueError):
        return None, None, "A data final da recorrência é inválida."
    return _validar_e_resumir_recurrence(
        ["RRULE:" + ";".join(partes)], inicio, fim, data_limite
    )


_DIAS_DA_SEMANA = ("segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo")
_NOMES_DOS_DIAS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
                   "sexta-feira", "sábado", "domingo")
_DIA_CITADO = re.compile(
    r"(?:\b(?:na|no|nesta|neste|nessa|nesse|esta|este|essa|esse|proxima|proximo|para|pra|ate|de|da|do)\s+"
    r"(?:(?:proxima|proximo)\s+)?(segunda|terca|quarta|quinta|sexta|sabado|domingo)(?:[- ]feira)?"
    r"|\b(segunda|terca|quarta|quinta|sexta)[- ]feira"
    r"|\b(sexta|sabado|domingo))\b"
    # "a sexta reunião", "na segunda semana": ordinal, não é dia.
    r"(?!\s+(?:semana|reuniao|parte|etapa|vez|fase|aula|edicao|rodada|opcao|sessao)\b)"
)


def _data_do_dia_da_semana(texto: str, hoje: date) -> date | None:
    """Data do único dia da semana citado ("na sexta"); None se não der para saber.

    O próprio dia de hoje só vale com "que vem"/"próxima" (semana seguinte):
    sem isso é ambíguo, e o pedido continua exigindo a data.
    """
    dias = {next(g for g in achado.groups() if g) for achado in _DIA_CITADO.finditer(texto)}
    if len(dias) != 1:
        return None
    distancia = (_DIAS_DA_SEMANA.index(dias.pop()) - hoje.weekday()) % 7
    if distancia == 0:
        if not re.search(r"\b(que vem|proxim[oa])\b", texto):
            return None
        distancia = 7
    return hoje + timedelta(days=distancia)


def _data_do_pedido(texto: str, agora: datetime) -> tuple[date | None, str | None]:
    """Valida datas explícitas antes que a LLM possa alterá-las."""
    texto = _normalizar(texto)
    datas: list[date] = []
    formatos = (
        (r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{4})(?!\d)", "BR"),
        (r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)", "ISO"),
    )
    for padrao, formato in formatos:
        for achado in re.finditer(padrao, texto):
            partes = [int(p) for p in achado.groups()]
            dia, mes, ano = partes if formato == "BR" else partes[::-1]
            try:
                datas.append(date(ano, mes, dia))
            except ValueError:
                return None, f"A data {achado.group()} não existe. Informe uma data válida."

    # dd/mm sem ano: a próxima vez que a data acontece. Sem "dia/em/no/para", o mês
    # precisa de dois dígitos (para "1/2 hora" ou "24/7" não virarem datas).
    sem_ano = (
        r"(?<![\d/])(\d{1,2})/(\d{2})(?![\d/])"
        r"|\b(?:dia|em|no|para|pra|data)\s+(\d{1,2})/(\d{1,2})(?![\d/])"
    )
    for achado in re.finditer(sem_ano, texto):
        dia, mes = (int(p) for p in achado.groups() if p)
        candidata = None
        for ano in (agora.year, agora.year + 1):
            try:
                candidata = date(ano, mes, dia)
            except ValueError:
                continue
            if candidata >= agora.date():
                break
        if candidata is None:
            return None, f"A data {dia:02d}/{mes:02d} não existe. Informe uma data válida."
        datas.append(candidata)

    if re.search(r"\bdepois de amanha\b", texto):
        datas.append(agora.date() + timedelta(days=2))
        texto = re.sub(r"\bdepois de amanha\b", "", texto)
    if re.search(r"\bamanha\b", texto):
        datas.append(agora.date() + timedelta(days=1))
    if re.search(r"\bhoje\b", texto):
        datas.append(agora.date())

    if not datas:
        do_dia_da_semana = _data_do_dia_da_semana(texto, agora.date())
        if do_dia_da_semana:
            datas.append(do_dia_da_semana)

    if len(set(datas)) > 1:
        return None, "Foram informadas datas diferentes. Envie um novo pedido completo."
    return (datas[0] if datas else None), None


def _calendario_para_o_prompt(agora: datetime) -> str:
    """Data atual e as datas relativas já calculadas (o LLM erra essa conta)."""
    hoje = agora.date()
    relativas = (f"hoje = {hoje.isoformat()}; amanhã = {(hoje + timedelta(days=1)).isoformat()}; "
                 f"depois de amanhã = {(hoje + timedelta(days=2)).isoformat()}")
    proximos = []
    for n in range(1, 8):
        dia = agora.date() + timedelta(days=n)
        proximos.append(f"{_NOMES_DOS_DIAS[dia.weekday()]} = {dia.isoformat()}")
    return (f"{agora.isoformat(timespec='seconds')} ({_NOMES_DOS_DIAS[agora.weekday()]})\n"
            f"{relativas}\n"
            f"Próximos dias: {'; '.join(proximos)}")


# Palavras que indicam um período maior que o dia citado.
_FALA_DE_INTERVALO = r"\b(semanas?|mes|meses|dias|entre|ate|proximos|proximas|a partir)\b"


def _consulta_do_dia(pedido: str, agora: datetime) -> dict | None:
    """Período do dia inteiro quando o texto cita exatamente um dia."""
    data, erro = _data_do_pedido(pedido, agora)
    if erro or data is None or re.search(_FALA_DE_INTERVALO, _normalizar(pedido)):
        return None
    inicio = datetime.combine(data, time.min, tzinfo=config.FUSO)
    return {"inicio": inicio.isoformat(), "fim": (inicio + timedelta(days=1)).isoformat()}


def _ajustar_data_da_consulta(
    pedido: str, periodo: PedidoVisualizacao, agora: datetime
) -> PedidoVisualizacao:
    """Se o texto cita UM dia e a LLM consultou outro, vale o dia do texto."""
    data, erro = _data_do_pedido(pedido, agora)
    if erro or data is None or re.search(_FALA_DE_INTERVALO, _normalizar(pedido)):
        return periodo
    if periodo.inicio.date() == data:
        return periodo
    deslocamento = data - periodo.inicio.date()
    return PedidoVisualizacao(
        inicio=periodo.inicio + deslocamento, fim=periodo.fim + deslocamento
    )


def _horario_acordado(inicio: datetime, fim: datetime) -> bool:
    """Proteção adicional ao cálculo de sono existente no agenda_engine.py."""
    inicio = inicio.astimezone(config.FUSO)
    fim = fim.astimezone(config.FUSO)
    # O evento cabe inteiro num período acordado (do perfil do usuário). Quem
    # dorme depois da meia-noite ainda está no período do dia anterior.
    for dia in (inicio.date() - timedelta(days=1), inicio.date()):
        acordar, dormir = periodo_acordado(dia)
        if acordar <= inicio and fim <= dormir:
            return True
    return False


def _horarios_do_cartao(valores: dict) -> tuple[datetime, datetime]:
    """Início e fim enviados pelo cartão de confirmação ("2026-12-03T14:00"), no fuso do projeto."""
    try:
        inicio = datetime.fromisoformat(str(valores["inicio"]))
        fim = datetime.fromisoformat(str(valores["fim"]))
    except (KeyError, TypeError, ValueError) as erro:
        raise ValueError("Informe dia e horário válidos.") from erro
    inicio = inicio.replace(tzinfo=config.FUSO) if inicio.tzinfo is None else inicio.astimezone(config.FUSO)
    fim = fim.replace(tzinfo=config.FUSO) if fim.tzinfo is None else fim.astimezone(config.FUSO)
    if fim <= inicio:
        raise ValueError("O fim deve ser depois do início.")
    return inicio, fim


def _texto_sobreposicoes(sobreposicoes: list[dict]) -> str:
    """"Esse horário se sobrepõe a 'Reunião' (03/12, 10:00-11:00)."""
    itens = []
    for evento in sobreposicoes:
        inicio = datetime.fromisoformat(evento["inicio"])
        fim = datetime.fromisoformat(evento["fim"])
        fixo = ", horário fixo que não está no Google Agenda" if evento.get("fixo") else ""
        itens.append(f"'{evento['titulo']}' ({inicio:%d/%m}, {inicio:%H:%M}-{fim:%H:%M}{fixo})")
    return f"Atenção: esse horário se sobrepõe a {', '.join(itens)}."


def _configuracao_recurrence_cartao(
    recurrence: list[str], inicio: datetime, fim: datetime
) -> dict | None:
    """Converte a RRULE validada para os controles editáveis do cartão."""
    regras, _, erro = _validar_e_resumir_recurrence(recurrence, inicio, fim)
    if erro or not regras:
        return None
    componentes = dict(
        parte.split("=", 1) for parte in regras[0].partition(":")[2].split(";")
    )
    limite = componentes.get("UNTIL")
    if limite:
        if re.fullmatch(r"\d{8}", limite):
            ate = datetime.strptime(limite, "%Y%m%d").date()
        else:
            ate = datetime.strptime(limite, "%Y%m%dT%H%M%SZ").replace(
                tzinfo=timezone.utc
            ).astimezone(config.FUSO).date()
        limite = ate.isoformat()
    return {
        "frequency": componentes["FREQ"],
        "interval": int(componentes.get("INTERVAL", "1")),
        "weekdays": componentes.get("BYDAY", "").split(",")
        if componentes.get("BYDAY")
        else [],
        "until": limite,
    }


def _cartao_da_operacao(operacao: dict) -> dict:
    """Cartão de edição/exclusão, com período e controles quando a edição é recorrente.

    Edição sem mudança de horário nem recorrência (só título, descrição ou local) não tem campos de data.
    """
    evento = operacao["evento"]
    cartao = {"acao": operacao["acao"],
              "evento": {campo: evento.get(campo) for campo in ("titulo", "inicio", "fim")}}
    if operacao["acao"] == "editar":
        entrada = operacao["entrada"]
        if "inicio" in entrada:
            cartao["inicio"] = entrada["inicio"]
            cartao["fim"] = entrada["fim"]
            cartao["sobreposicoes"] = operacao.get("sobreposicoes") or []
        if entrada.get("recurrence"):
            inicio = datetime.fromisoformat(entrada.get("inicio", evento["inicio"]))
            fim = datetime.fromisoformat(entrada.get("fim", evento["fim"]))
            configuracao = _configuracao_recurrence_cartao(
                entrada["recurrence"], inicio, fim
            )
            if configuracao is not None:
                cartao["inicio"] = entrada.get("inicio", evento["inicio"])
                cartao["fim"] = entrada.get("fim", evento["fim"])
                cartao["recurrence_config"] = configuracao
        cartao["alteracoes"] = {campo: entrada[campo] for campo in ("titulo", "descricao", "local")
                                if campo in entrada}
        if "recurrence" in entrada:
            recurrence = entrada["recurrence"]
            if not recurrence:
                cartao["resumo_recurrence"] = "Remover recorrência"
            else:
                inicio = datetime.fromisoformat(entrada.get("inicio", evento["inicio"]))
                fim = datetime.fromisoformat(entrada.get("fim", evento["fim"]))
                _, resumo, erro = _validar_e_resumir_recurrence(
                    recurrence, inicio, fim
                )
                cartao["resumo_recurrence"] = (
                    resumo if resumo and not erro else "; ".join(recurrence)
                )
        if operacao["entrada"].get("escopo"):
            cartao["escopo_edicao"] = operacao["entrada"]["escopo"]
    elif operacao["acao"] == "excluir":
        cartao["escopo_exclusao"] = operacao["entrada"].get("escopo")
    return cartao


_NOME_DO_PRAZO = {"tranquilo": "TRANQUILO", "corrido": "CORRIDO", "impossivel": "IMPOSSÍVEL"}


def _prazo_em_texto(classificacao) -> str:
    return _NOME_DO_PRAZO.get(str(classificacao), str(classificacao).upper())


_SIGLAS_DOS_DIAS = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")


def _dias_inteiros_por_dia(blocos: list[dict]) -> list[dict]:
    """Quebra cada evento de dia inteiro em pedaços de um dia (um por data).

    Uma viagem de três dias vira três pedaços, e o usuário pode liberar só
    alguns deles. Cada pedaço guarda o id do evento, que é o que
    verificar_disponibilidade compara em ``dias_autorizados``.
    """
    pedacos = []
    for bloco in blocos:
        inicio = datetime.fromisoformat(str(bloco["inicio"])).astimezone(config.FUSO)
        fim = datetime.fromisoformat(str(bloco["fim"])).astimezone(config.FUSO)
        dia = inicio.date()
        while datetime.combine(dia, time.min, tzinfo=config.FUSO) < fim:
            comeco = max(inicio, datetime.combine(dia, time.min, tzinfo=config.FUSO))
            termino = min(fim, datetime.combine(dia + timedelta(days=1), time.min, tzinfo=config.FUSO))
            if comeco < termino:
                pedacos.append({
                    "id": bloco.get("id"),
                    "titulo": bloco.get("titulo") or "Evento de dia inteiro",
                    "inicio": comeco.isoformat(),
                    "fim": termino.isoformat(),
                    "data": dia.isoformat(),
                })
            dia += timedelta(days=1)
    return pedacos


def _resumo_dos_dias(pedacos: list[dict]) -> list[dict]:
    """Um item por data ocupada, com os títulos dos eventos de dia inteiro."""
    por_data: dict[str, list[str]] = {}
    for pedaco in pedacos:
        titulos = por_data.setdefault(pedaco["data"], [])
        if pedaco["titulo"] not in titulos:
            titulos.append(pedaco["titulo"])
    return [
        {
            "data": data,
            "dia_semana": _SIGLAS_DOS_DIAS[date.fromisoformat(data).weekday()],
            "eventos": titulos,
        }
        for data, titulos in sorted(por_data.items())
    ]


def _texto_dos_dias(resumo: list[dict]) -> str:
    """"**seg 08/12** (Viagem) e **ter 09/12** (Viagem)"."""
    partes = [
        f"**{dia['dia_semana']} {date.fromisoformat(dia['data']):%d/%m}** ({', '.join(dia['eventos'])})"
        for dia in resumo
    ]
    if len(partes) == 1:
        return partes[0]
    return ", ".join(partes[:-1]) + " e " + partes[-1]


def _aviso_dia_inteiro(resumo: list[dict]) -> str:
    plural = len(resumo) > 1
    return (
        f"⚠️ {'Os dias' if plural else 'O dia'} {_texto_dos_dias(resumo)} "
        f"{'estão marcados' if plural else 'está marcado'} como **ocupado o dia inteiro** "
        "na sua agenda."
    )


class AgenteSupervisor:
    def __init__(
        self,
        visualizador: AgenteVisualizar | None = None,
        criador: AgenteCriar | None = None,
        consultar_llm: Callable[[str], str] | None = None,
        planejador=None,
        editor: AgenteEditar | None = None,
        excluidor: AgenteExcluir | None = None,
    ):
        self.visualizador = visualizador if visualizador is not None else AgenteVisualizar()
        self.criador = criador if criador is not None else AgenteCriar()
        self.editor = editor if editor is not None else AgenteEditar()
        self.excluidor = excluidor if excluidor is not None else AgenteExcluir()
        self.consultar_llm = consultar_llm if consultar_llm is not None else perguntar
        self.planejador = planejador
        # A confirmação e a escolha de escopo são estados únicos por conversa.
        self.evento_pendente = None
        self.cronograma_pendente = None
        self.operacao_pendente = None
        self.lote_pendente = None
        self.exclusao_recorrente_pendente = None
        self.consulta_pendente = None
        # Edição/exclusão no chat: o evento a procurar (título, dia e hora),
        # confirmado no cartão antes da busca.
        self.busca_pendente = None
        # Sobreposições já mostradas no cartão do evento pendente (a pessoa decidiu vê-las).
        self.sobreposicoes_mostradas: list[dict] = []
        # Chat web: a consulta e a busca do evento a editar/excluir também esperam
        # o cartão de confirmação (período, dia e hora editáveis). Fora dele
        # (CLI, testes), consulta e procura direto, como antes.
        self.confirmar_visualizacao = False
        self.autorizacao_dia_inteiro_pendente = None
        self.dias_inteiros_autorizados = []
        # Dias inteiros que o usuário aceitou ocupar com o evento avulso pendente.
        self.dias_inteiros_do_evento: list[dict] = []
        self.resumo_recurrence_pendente: str | None = None

    def _dias_inteiros_no_periodo(
        self, inicio: datetime, fim: datetime, ignorar_id: str | None = None
    ) -> list[dict]:
        """Pedaços (um por dia) dos eventos de dia inteiro ocupados que cruzam o período.

        Devolve [] se não houver nenhum ou se a agenda não puder ser consultada
        (aí quem chamou segue o fluxo normal, só com o aviso de sobreposição).
        """
        try:
            resposta = self.visualizador.executar_json(
                {"inicio": inicio.isoformat(), "fim": fim.isoformat()},
                incluir_ocupados=True,
            )
            ocupados = resposta["dados"]["ocupados"]
            if resposta.get("status") != "sucesso" or not isinstance(ocupados, list):
                return []
            blocos = [
                bloco for bloco in ocupados
                if isinstance(bloco, dict)
                and bloco.get("tipo") == "dia_inteiro"
                and bloco_bloqueia(bloco["tipo"], bloco.get("transparencia"))
                and not (ignorar_id and bloco.get("id") == ignorar_id)
            ]
            return [
                pedaco for pedaco in _dias_inteiros_por_dia(blocos)
                if datetime.fromisoformat(pedaco["inicio"]) < fim
                and datetime.fromisoformat(pedaco["fim"]) > inicio
            ]
        except Exception:
            return []

    def interpretar_prazo(self, texto: str) -> date | None:
        """Prazo de entrega escrito no pedido ("até amanhã", "tenho uma semana", "20/12")."""
        return interpretar_prazo(texto, datetime.now(config.FUSO))

    def receber_planejamento(self, prazo: str, tarefas: list | None = None) -> dict:
        """Recebe e valida as subtarefas devolvidas pelo Planejador.

        Valida as tarefas já geradas pelo POST /projetos.
        """

        if tarefas is None:
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": "Informe a lista de tarefas."
            }

        try:
            data_prazo = date.fromisoformat(prazo)

            if data_prazo.isoformat() != prazo:
                raise ValueError()

        except (ValueError, TypeError):
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": "Informe o prazo no formato AAAA-MM-DD."
            }

        try:
            resposta = {"tarefas": tarefas}

            plano = RespostaPlanejador.model_validate(resposta)

            tarefas = sorted(
                plano.tarefas,
                key=lambda tarefa: tarefa.etapa
            )

            if any(not tarefa.titulo.strip() for tarefa in tarefas):
                raise ValueError("Existe uma tarefa com título vazio.")

            tarefas = [com_lista_de_dependencias(tarefa.model_dump(exclude_none=True)) for tarefa in tarefas]
            # Só etapas anteriores: o encaixe nunca espera por uma etapa que vem depois.
            validar_dependencias(tarefas)

        except (ValidationError, ValueError, TypeError) as erro:
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": f"Resposta inválida do Planejador: {erro}"
            }

        except Exception as erro:
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": f"Falha ao executar o Planejador: {erro}"
            }

        return {
            "status": "sucesso",
            "acao": "planejar",
            "mensagem": f"Recebi {len(tarefas)} tarefas do Planejador.",
            "dados": {
                "prazo": prazo,
                "tarefas": tarefas
            }
        }

        
    def consultar_periodos_projeto(self, prazo: str, tarefas: list | None = None) -> dict:
        """Recebe as tarefas e consulta os horários livres até o prazo."""

        # 1. Recebe e valida as tarefas do Planejador.
        planejamento = self.receber_planejamento(prazo, tarefas)

        if planejamento["status"] != "sucesso":
            return planejamento

        # 2. Define o período da consulta.
        inicio = datetime.now(config.FUSO)

        data_prazo = date.fromisoformat(prazo)

        # Inclui todo o dia do prazo.
        fim = datetime.combine(
            data_prazo + timedelta(days=1),
            time.min,
            tzinfo=config.FUSO
        )

        if fim <= inicio:
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": "O prazo do projeto já passou."
            }

        # 3. Monta o JSON esperado pelo Agente Visualizar.
        pedido_visualizacao = {
            "inicio": inicio.isoformat(),
            "fim": fim.isoformat()
        }

        # 4. Solicita os horários livres.
        try:
            resposta = self.visualizador.executar_json(
                pedido_visualizacao,
                incluir_ocupados=True
            )

        except Exception as erro:
            return {
                "status": "erro",
                "acao": "visualizar",
                "mensagem": f"Falha ao consultar a agenda: {erro}"
            }

        if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
            return {
                "status": "erro",
                "acao": "visualizar",
                "mensagem": "Não foi possível consultar os horários livres.",
                "erro": resposta.get("erro") if isinstance(resposta, dict) else None
            }

        dados = resposta.get("dados")

        if not isinstance(dados, dict) or not isinstance(dados.get("livres"), list):
            return {
                "status": "erro",
                "acao": "visualizar",
                "mensagem": "O Visualizar retornou dados inválidos."
            }
        try:
            if not isinstance(dados.get("ocupados"), list):
                raise ValueError("Lista de eventos ocupados inválida.")

            ocupados = [
                Bloco(**evento)
                for evento in dados["ocupados"]
            ]

            dias_ocupados = [
                bloco
                for bloco in ocupados
                if bloco.tipo == "dia_inteiro"
                and bloco_bloqueia(bloco.tipo, bloco.transparencia)
            ]

            ids_ignorados = {
                bloco.id
                for bloco in dias_ocupados
                if bloco.id
            }

            livres_alternativos = dados["livres"]

            if ids_ignorados:
                livres_alternativos = [
                    livre.model_dump(mode="json")
                    for livre in calcular_livres_com_excecoes(
                        ocupados,
                        inicio,
                        fim,
                        ids_ignorados
                    )
                ]

        except (ValueError, TypeError, KeyError) as erro:
            return {
                "status": "erro",
                "acao": "visualizar",
                "mensagem": f"Falha ao calcular disponibilidade: {erro}"
            }

        # 5. Junta as tarefas e os períodos livres.
        return {
            "status": "sucesso",
            "acao": "planejar",
            "mensagem": "Tarefas e horários livres recebidos com sucesso.",
            "periodo": resposta.get("periodo"),
            "dados": {
                "prazo": prazo,
                "tarefas": planejamento["dados"]["tarefas"],
                "livres": dados["livres"],
                "total_minutos_livres": dados["total_minutos_livres"],
                "livres_alternativos": livres_alternativos,
                # Para recalcular os livres quando o usuário libera só alguns dias.
                "ocupados": [bloco.model_dump(mode="json") for bloco in ocupados],
                "inicio": inicio.isoformat(),
                "fim": fim.isoformat(),
                "dias_ocupados": [
                    bloco.model_dump(mode="json")
                    for bloco in dias_ocupados
                ]
            }
        }
    def preparar_agendamento(self, prazo: str, tarefas: list | None = None) -> dict:
        """Classifica o prazo e prepara a previa, sem criar eventos."""
        self.cronograma_pendente = None
        self.autorizacao_dia_inteiro_pendente = None
        self.dias_inteiros_autorizados = []
        if self.evento_pendente is not None:
            return {
                "status": "erro", "acao": "planejar",
                "mensagem": "Confirme ou cancele o evento individual pendente primeiro."
            }
        if self.operacao_pendente is not None:
            return {
                "status": "erro", "acao": "planejar",
                "mensagem": "Confirme ou cancele a alteração de evento pendente primeiro."
            }

        consulta = self.consultar_periodos_projeto(prazo, tarefas)
        if consulta.get("status") != "sucesso":
            return consulta

        tarefas = consulta["dados"]["tarefas"]
        livres = consulta["dados"]["livres"]
        dias_ocupados = consulta["dados"].get("dias_ocupados", [])

        agora = datetime.now(config.FUSO)

        resultado = self._classificar_cronograma(
            tarefas, livres, agora
        )

        if dias_ocupados:
            if "classificacao" not in resultado:
                return resultado

            resultado_alternativo = self._classificar_cronograma(
                tarefas, consulta["dados"]["livres_alternativos"], agora
            )
            if "classificacao" not in resultado_alternativo:
                return resultado_alternativo

            pedacos = _dias_inteiros_por_dia(dias_ocupados)
            self.autorizacao_dia_inteiro_pendente = {
                "original": resultado,
                "alternativo": resultado_alternativo,
                "dias_ocupados": dias_ocupados,
                "pedacos": pedacos,
                "tarefas": tarefas,
                "ocupados": consulta["dados"].get("ocupados", []),
                "inicio": consulta["dados"].get("inicio"),
                "fim": consulta["dados"].get("fim"),
            }

            return self._solicitar_autorizacao_dia_inteiro(
                resultado,
                resultado_alternativo,
                dias_ocupados,
                _resumo_dos_dias(pedacos),
            )

        if resultado["status"] == "confirmacao":
            self.cronograma_pendente = resultado["dados"]["eventos"]

        return resultado

    def _solicitar_autorizacao_dia_inteiro(
        self,
        original: dict,
        alternativo: dict,
        dias_ocupados: list,
        dias: list[dict] | None = None,
    ) -> dict:
        """Pergunta quais dias marcados como ocupados o dia inteiro podem receber etapas."""
        dias = dias if dias is not None else _resumo_dos_dias(_dias_inteiros_por_dia(dias_ocupados))
        classificacao_original = original["classificacao"]
        classificacao_alternativa = alternativo["classificacao"]

        mensagem = (
            f"{_aviso_dia_inteiro(dias)} Por padrão, não coloco etapas nesses dias.\n\n"
            f"- Respeitando {'esses dias' if len(dias) > 1 else 'esse dia'}: "
            f"prazo **{_prazo_em_texto(classificacao_original)}**.\n"
            f"- Liberando {'todos' if len(dias) > 1 else 'esse dia'}: "
            f"prazo **{_prazo_em_texto(classificacao_alternativa)}**.\n\n"
        )
        if classificacao_original == classificacao_alternativa:
            mensagem += "A classificação do prazo é a mesma nos dois casos.\n\n"
        mensagem += (
            "Escolha quais dias posso usar para as etapas."
            if len(dias) > 1
            else "Posso usar esse dia para as etapas?"
        )

        return {
            "status": "autorizacao_dia_inteiro",
            "acao": "planejar",
            "mensagem": mensagem,
            "dados": {
                "classificacao_original": classificacao_original,
                "classificacao_alternativa": classificacao_alternativa,
                "dias": dias,
                "dias_ocupados": dias_ocupados,
            },
        }

    def _classificar_cronograma(
        self,
        tarefas: list,
        livres: list,
        agora: datetime
    ) -> dict:
        """Classifica o prazo com base nas tarefas e nos horários livres."""

        try:
            try:
                eventos, detalhes = encaixar_tarefas_pomodoro(
                    tarefas, livres, agora=agora,
                )
                classificacao = "tranquilo"
            except SemEspacoPomodoro:
                # Recalcula TODAS as tarefas sem Pomodoro, nao apenas as que faltaram.
                try:
                    eventos, detalhes = encaixar_tarefas_pomodoro(
                        tarefas, livres, agora=agora, usar_pomodoro=False,
                    )
                    classificacao = "corrido"
                except SemEspacoPomodoro:
                    deficit = calcular_deficit_minimo(
                        tarefas, livres, agora=agora,
                    )
                    if deficit:
                        motivo = (f"Faltam pelo menos {deficit} minutos de "
                                  "capacidade, mantendo 2h livres por dia.")
                    else:
                        motivo = ("A soma dos minutos seria suficiente, mas "
                                  "as janelas livres nao comportam todas as tarefas.")
                    return {
                        "status": "erro", "acao": "planejar",
                        "classificacao": "impossivel",
                        "mensagem": ("Prazo IMPOSSIVEL: as tarefas nao cabem "
                                     "ate a data limite, nem sem Pomodoro. " + motivo +
                                     " Nenhum evento foi criado."),
                        "dados": {
                            "classificacao": "impossivel",
                            "minutos_faltantes_minimos": deficit,
                            "eventos": [],
                        },
                    }
        except (ValueError, KeyError, TypeError) as erro:
            return {"status": "erro", "acao": "planejar", "mensagem": str(erro)}

        if classificacao == "tranquilo":
            mensagem = ("Prazo TRANQUILO: todas as tarefas cabem com Pomodoro "
                        "e com a reserva diaria de 2h. Confira a previa e "
                        "responda 'sim' ou 'nao'.")
        else:
            mensagem = ("Prazo CORRIDO: com Pomodoro nao coube. "
                        "Todas as tarefas foram reorganizadas SEM Pomodoro, "
                        "mantendo 2h livres por dia. Confira a previa e "
                        "responda 'sim' ou 'nao'.")
        return {
            "status": "confirmacao", "acao": "planejar",
            "classificacao": classificacao,
            "mensagem": mensagem,
            "dados": {
                "classificacao": classificacao,
                "eventos": eventos,
                "pomodoros": detalhes,
            },
        }
    def confirmar_autorizacao_dia_inteiro(
        self,
        autorizado: bool,
        dias: list[str] | None = None,
    ) -> dict:
        """Resposta à pergunta dos dias inteiros.

        ``autorizado=False`` respeita todos os dias. ``autorizado=True`` libera os
        dias de ``dias`` (datas AAAA-MM-DD) ou, sem a lista, todos eles. Se a
        escolha mudar a classificação do prazo, a prévia vem com
        ``prazo_alterado`` e uma mensagem pedindo para o usuário revisar.
        """
        pendencia = self.autorizacao_dia_inteiro_pendente

        if pendencia is None:
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": "Não existe autorização pendente."
            }

        if not isinstance(autorizado, bool):
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": "Informe sim ou não."
            }

        pedacos = pendencia.get("pedacos") or _dias_inteiros_por_dia(pendencia["dias_ocupados"])
        datas_ocupadas = {pedaco["data"] for pedaco in pedacos}
        if not autorizado:
            liberadas: set[str] = set()
        elif dias is None:
            liberadas = datas_ocupadas
        else:
            liberadas = set(dias)
            if not liberadas <= datas_ocupadas:
                # A pergunta continua aberta: o usuário pode escolher de novo.
                return {
                    "status": "erro",
                    "acao": "planejar",
                    "mensagem": "Escolha apenas dias que estão marcados como ocupados."
                }

        self.autorizacao_dia_inteiro_pendente = None
        self.dias_inteiros_autorizados = []

        original = pendencia["original"]
        if not liberadas:
            resultado = original
        elif liberadas == datas_ocupadas:
            resultado = pendencia["alternativo"]
        else:
            resultado = self._classificar_cronograma(
                pendencia["tarefas"],
                self._livres_liberando(pendencia, liberadas),
                datetime.now(config.FUSO),
            )

        if resultado["status"] == "confirmacao":
            self.dias_inteiros_autorizados = [
                pedaco for pedaco in pedacos
                if pedaco["id"] and pedaco["data"] in liberadas
            ]
            self.cronograma_pendente = resultado["dados"]["eventos"]

        resultado = {
            **resultado,
            "dados": {**(resultado.get("dados") or {}), "dias_liberados": sorted(liberadas)},
        }
        classificacao = resultado.get("classificacao")
        classificacao_original = original.get("classificacao")
        if liberadas and classificacao and classificacao != classificacao_original:
            liberados = [dia for dia in _resumo_dos_dias(pedacos) if dia["data"] in liberadas]
            resultado["prazo_alterado"] = True
            resultado["classificacao_original"] = classificacao_original
            resultado["mensagem"] = (
                f"⚠️ **O prazo mudou.** Liberando {_texto_dos_dias(liberados)}, ele passa de "
                f"**{_prazo_em_texto(classificacao_original)}** para **{_prazo_em_texto(classificacao)}**. "
                "Revise as etapas abaixo e confirme só se tiver certeza de que quer "
                "trabalhar nesses dias.\n\n" + resultado["mensagem"]
            )
        return resultado

    def simular_dias_inteiros(self, dias: list[str]) -> dict:
        """Classificação do prazo liberando só ``dias``, sem responder à pergunta.

        É o que o cartão mostra a cada clique. Nada muda no Supervisor: a
        pergunta continua aberta e nenhum cronograma fica pendente.
        """
        pendencia = self.autorizacao_dia_inteiro_pendente
        if pendencia is None:
            return {"status": "erro", "acao": "planejar", "mensagem": "Não existe autorização pendente."}

        pedacos = pendencia.get("pedacos") or _dias_inteiros_por_dia(pendencia["dias_ocupados"])
        datas_ocupadas = {pedaco["data"] for pedaco in pedacos}
        liberadas = set(dias)
        if not liberadas <= datas_ocupadas:
            return {"status": "erro", "acao": "planejar",
                    "mensagem": "Escolha apenas dias que estão marcados como ocupados."}

        if not liberadas:
            classificacao = pendencia["original"].get("classificacao")
        elif liberadas == datas_ocupadas:
            classificacao = pendencia["alternativo"].get("classificacao")
        else:
            # Cada combinação é calculada uma vez por pergunta.
            simuladas = pendencia.setdefault("simuladas", {})
            chave = ",".join(sorted(liberadas))
            if chave not in simuladas:
                resultado = self._classificar_cronograma(
                    pendencia["tarefas"],
                    self._livres_liberando(pendencia, liberadas),
                    datetime.now(config.FUSO),
                )
                simuladas[chave] = resultado.get("classificacao")
            classificacao = simuladas[chave]

        if classificacao is None:
            return {"status": "erro", "acao": "planejar", "mensagem": "Não consegui calcular o prazo."}
        return {
            "status": "sucesso", "acao": "planejar",
            "classificacao": classificacao,
            "prazo_alterado": classificacao != pendencia["original"].get("classificacao"),
            "dias_liberados": sorted(liberadas),
        }

    def _livres_liberando(self, pendencia: dict, liberadas: set[str]) -> list[dict]:
        """Horários livres do projeto com só os dias de ``liberadas`` desbloqueados."""
        inicio = datetime.fromisoformat(pendencia["inicio"])
        fim = datetime.fromisoformat(pendencia["fim"])
        blocos = []
        for bloco in pendencia["ocupados"]:
            if bloco.get("tipo") != "dia_inteiro":
                blocos.append(Bloco(**bloco))
                continue
            # O evento de dia inteiro continua ocupando os dias que não foram liberados.
            for pedaco in _dias_inteiros_por_dia([bloco]):
                if pedaco["data"] not in liberadas:
                    blocos.append(Bloco(**{**bloco, "inicio": pedaco["inicio"], "fim": pedaco["fim"]}))
        return [
            livre.model_dump(mode="json")
            for livre in calcular_livres_com_excecoes(blocos, inicio, fim, set())
        ]

    def confirmar_agendamento(self, confirmado: bool) -> dict:
        """Cria o cronograma somente com confirmação explícita."""
        eventos = self.cronograma_pendente
        if eventos is None:
            return {"status": "erro", "acao": "planejar", "mensagem": "Não existe cronograma aguardando confirmação."}

        # Apaga a pendência: outro 'sim' não pode repetir a criação.
        self.cronograma_pendente = None
        dias_autorizados = self.dias_inteiros_autorizados

        self.dias_inteiros_autorizados = []

        opcoes = {}

        if dias_autorizados:
            opcoes["dias_autorizados"] = dias_autorizados

        if not confirmado:
            return {"status": "cancelado", "acao": "planejar", "mensagem": "Cancelado. Nenhum evento foi criado."}

        # Etapas de projeto nunca ocupam um horário fixo (o perfil pode ter mudado
        # depois da prévia): nesse caso nada é criado.
        for evento in eventos:
            fixos = horarios_fixos.sobrepostos(datetime.fromisoformat(evento["inicio"]),
                                               datetime.fromisoformat(evento["fim"]))
            if fixos:
                return {
                    "status": "erro", "acao": "planejar",
                    "mensagem": (f"O horário de '{evento['titulo']}' cai no seu horário fixo "
                                 f"'{fixos[0]['titulo']}'. Nenhum evento foi criado. Peça o planejamento de novo."),
                }

        # Checa TODOS os horários antes de criar o primeiro evento.
        for evento in eventos:
            if not self.verificar_disponibilidade(evento, **opcoes):
                return {
                    "status": "erro", "acao": "planejar",
                    "mensagem": f"O horário de '{evento['titulo']}' não está mais livre. Nenhum evento foi criado."
                }

        # Um código por plano agendado: vai em cada evento criado (no Google e
        # no banco local) e liga as sessões ao mesmo projeto.
        projeto_id = uuid.uuid4().hex[:12]
        criados = []
        for evento in eventos:
            # Também verifica imediatamente antes de cada criação.
            if not self.verificar_disponibilidade(evento, **opcoes):
                return {
                    "status": "parcial" if criados else "erro",
                    "acao": "planejar",
                    "mensagem": "A disponibilidade mudou durante o agendamento. Confira a agenda antes de tentar novamente.",
                    "dados": {"eventos_criados": criados, "projeto_id": projeto_id}
                }

            try:
                resposta = self.criador.executar_json({**evento, "projeto_id": projeto_id})
            except Exception as erro:
                return {
                    "status": "parcial" if criados else "erro",
                    "acao": "planejar",
                    "mensagem": f"Falha ao criar evento: {erro}. Confira a agenda antes de tentar novamente.",
                    "dados": {"eventos_criados": criados, "projeto_id": projeto_id}
                }

            if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
                return {
                    "status": "parcial" if criados else "erro",
                    "acao": "planejar",
                    "mensagem": "O Google não confirmou uma das criações. Confira a agenda antes de tentar novamente.",
                    "dados": {"eventos_criados": criados, "projeto_id": projeto_id}
                }

            try:
                criado = resposta["dados"]["evento"]
                story_points = evento.get("story_points")
                criado["story_points"] = story_points if isinstance(story_points, int) else 0
                criado["projeto_id"] = projeto_id
                criados.append(criado)
            except (KeyError, TypeError):
                return {
                    "status": "parcial",
                    "acao": "planejar",
                    "mensagem": "O Criar confirmou sucesso, mas não devolveu os dados do evento. Verifique sua agenda.",
                    "dados": {"eventos_criados": criados, "projeto_id": projeto_id}
                }

            # O Criar sinaliza se o Google devolveu um horário diferente do pedido.
            conferencia = (resposta.get("fluxo") or {}).get("fim", {}).get("detalhe") or {}
            if conferencia.get("periodo_confere") is False:
                return {
                    "status": "parcial", "acao": "planejar",
                    "mensagem": "O Google devolveu um horário diferente do solicitado. Verifique sua agenda.",
                    "dados": {"eventos_criados": criados, "projeto_id": projeto_id}
                }

        return {
            "status": "sucesso", "acao": "planejar",
            "mensagem": f"{len(criados)} tarefas criadas no Google Calendar!",
            "dados": {"eventos_criados": criados, "projeto_id": projeto_id}
        }

    def verificar_disponibilidade(self, evento: dict, dias_autorizados: list[dict] | None = None) -> bool:
        """Só permite horários acordado que estejam inteiramente livres na agenda."""
        try:
            inicio = datetime.fromisoformat(evento["inicio"])
            fim = datetime.fromisoformat(evento["fim"])
            if inicio >= fim or not _horario_acordado(inicio, fim):
                return False
            # O Visualizar filtra janelas menores que DURACAO_MINIMA_LIVRE.
            # Para uma parte curta, confira os ocupados do intervalo exato,
            # sem alterar a configuração de visualização nem forçar um gap.
            if dias_autorizados or fim - inicio < config.DURACAO_MINIMA_LIVRE:
                resposta = self.visualizador.executar_json(
                    {"inicio": evento["inicio"], "fim": evento["fim"]},
                    incluir_ocupados=True,
                )
                if resposta.get("status") != "sucesso":
                    return False
                ocupados = resposta["dados"]["ocupados"]
                if not isinstance(ocupados, list):
                    return False
                for bloco in ocupados:

                    if not bloco_bloqueia(
                        bloco["tipo"],
                        bloco.get("transparencia")
                    ):
                        continue

                    a = datetime.fromisoformat(bloco["inicio"])
                    b = datetime.fromisoformat(bloco["fim"])

                    if a < fim and b > inicio:

                        if bloco["tipo"] == "dia_inteiro":

                            autorizado = any(
                                bloco["id"] == permitido["id"]
                                and max(a, inicio) >= datetime.fromisoformat(
                                    permitido["inicio"]
                                )
                                and min(b, fim) <= datetime.fromisoformat(
                                    permitido["fim"]
                                )
                                for permitido in (dias_autorizados or [])
                            )

                            if autorizado:
                                continue

                        return False

                return True
            resposta = self.visualizador.executar_json({
                "inicio": evento["inicio"], "fim": evento["fim"],
                # Aqui qualquer lacuna conta: um evento de 15 min também cabe.
                "duracao_minima_minutos": 0,
            })
            if resposta.get("status") != "sucesso":
                return False
            for bloco in resposta["dados"]["livres"]:
                livre_inicio = datetime.fromisoformat(bloco["inicio"])
                livre_fim = datetime.fromisoformat(bloco["fim"])
                if livre_inicio <= inicio and livre_fim >= fim:
                    return True
        except Exception:
            # Não permita agendar sem uma consulta de disponibilidade válida.
            return False
        return False

    def sobreposicoes(self, inicio: str, fim: str, ignorar_id: str | None = None) -> list[dict] | None:
        """Eventos da agenda e horários fixos que se sobrepõem ao intervalo (None se a agenda não respondeu).

        Horários fixos vêm com "fixo": True (não estão no Google Agenda).

        ``ignorar_id``: o próprio evento, na edição. Eventos de dia inteiro só
        contam quando ``DIA_INTEIRO_BLOQUEIA`` está ligado (o pedido de permissão
        para dias ocupados o dia inteiro é feito à parte, por ``_dias_inteiros_no_periodo``).
        """
        try:
            resposta = self.visualizador.executar_json({"inicio": inicio, "fim": fim}, incluir_ocupados=True)
            if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
                return None
            # Com incluir_ocupados, o Visualizar sempre manda a lista (vazia se nada ocupa).
            ocupados = resposta["dados"].get("ocupados", [])
            if not isinstance(ocupados, list):
                return None
            a, b = datetime.fromisoformat(inicio), datetime.fromisoformat(fim)
            encontrados = []
            for bloco in ocupados:
                if not isinstance(bloco, dict) or (ignorar_id and bloco.get("id") == ignorar_id):
                    continue
                if bloco.get("tipo") == "dia_inteiro" and not config.DIA_INTEIRO_BLOQUEIA:
                    continue
                if datetime.fromisoformat(bloco["inicio"]) < b and datetime.fromisoformat(bloco["fim"]) > a:
                    encontrados.append({campo: bloco.get(campo) for campo in ("titulo", "inicio", "fim")})
            # Horários fixos do perfil (aula, trabalho...), que não estão no Google Agenda.
            return encontrados + horarios_fixos.sobrepostos(a, b)
        except Exception:
            # Sem uma consulta válida, não dá para dizer que o horário está livre.
            return None

    def confirmar_evento(self, confirmado: bool, valores: dict | None = None) -> dict:
        """Cria (ou descarta) o evento avulso que está aguardando confirmação.

        ``valores``: período e, quando recorrente, as configurações editadas no cartão.
        Se não servirem (passado, sono, ocupado), o cartão volta com o motivo e
        a pendência continua.
        """
        evento = self.evento_pendente
        if evento is None:
            return {"status": "erro", "acao": "criar", "mensagem": "Não existe evento aguardando confirmação."}

        if confirmado and valores:
            corrigido, motivo = self._evento_corrigido(evento, valores)
            if motivo:
                return self._pedir_criacao(
                    evento,
                    aviso=motivo,
                    sobreposicoes=self.sobreposicoes_mostradas,
                    resumo_recurrence=self.resumo_recurrence_pendente,
                )
            if "recurrence_config" in valores:
                _, self.resumo_recurrence_pendente, _ = _validar_e_resumir_recurrence(
                    corrigido["recurrence"],
                    datetime.fromisoformat(corrigido["inicio"]),
                    datetime.fromisoformat(corrigido["fim"]),
                )
            horario_alterado = (corrigido["inicio"], corrigido["fim"]) != (
                evento["inicio"], evento["fim"]
            )
            if corrigido != evento:
                # Uma alteração na recorrência também deve substituir o evento pendente.
                self.evento_pendente = evento = corrigido
            if horario_alterado:
                # Novo horário: as sobreposições avisadas antes não valem mais para ele.
                self.sobreposicoes_mostradas = []

        if confirmado:
            # Sobreposição que a pessoa ainda não viu (horário corrigido, ou um
            # evento criado depois da prévia): o cartão volta com o aviso.
            conflitos = self.sobreposicoes(evento["inicio"], evento["fim"])
            if conflitos is None:
                self.evento_pendente = None
                self.resumo_recurrence_pendente = None
                return {"status": "erro", "acao": "criar",
                        "mensagem": "Não consegui consultar sua agenda para esse horário. Nenhum evento foi criado."}
            if any(conflito not in self.sobreposicoes_mostradas for conflito in conflitos):
                self.sobreposicoes_mostradas = conflitos
                return self._pedir_criacao(
                    evento,
                    sobreposicoes=conflitos,
                    resumo_recurrence=self.resumo_recurrence_pendente,
                )

        # Apaga a pendência antes de criar: um segundo "sim" não repete o evento.
        self.evento_pendente = None
        self.sobreposicoes_mostradas = []
        self.dias_inteiros_do_evento = []
        self.resumo_recurrence_pendente = None
        if not confirmado:
            return {"status": "cancelado", "acao": "criar", "mensagem": "Agendamento cancelado. Nenhum evento foi criado."}

        self.cronograma_pendente = None
        try:
            # O início pode ter passado desde que a prévia foi mostrada.
            PedidoCriacao.model_validate(evento)
        except ValidationError:
            return {"status": "erro", "acao": "criar", "mensagem": "O evento já não está em uma data futura. Nenhum evento foi criado."}
        inicio, fim = datetime.fromisoformat(evento["inicio"]), datetime.fromisoformat(evento["fim"])
        if not _horario_acordado(inicio, fim):
            return {"status": "erro", "acao": "criar", "mensagem": "Esse horário cai no seu sono. Nenhum evento foi criado."}
        try:
            resposta = self.criador.executar_json(evento)
        except Exception as erro:
            return {"status": "erro", "acao": "criar", "mensagem": f"Falha ao criar evento: {erro}"}
        if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
            detalhe = resposta.get("erro") if isinstance(resposta, dict) else None
            mensagem = detalhe.get("mensagem") if isinstance(detalhe, dict) else "Falha desconhecida."
            return {"status": "erro", "acao": "criar", "mensagem": f"Não foi possível criar o evento: {mensagem}"}
        try:
            criado = resposta["dados"]["evento"]
            return {"status": "sucesso", "acao": "criar", "mensagem": f"Evento '{criado['titulo']}' criado com sucesso!", "dados": criado}
        except (KeyError, TypeError):
            return {"status": "erro", "acao": "criar", "mensagem": "O Google confirmou a criação, mas não devolveu os dados. Confira sua agenda antes de tentar novamente."}

    def _pedir_confirmacao_lote(self, lote: dict, aviso: str | None = None) -> dict:
        indice = lote["indice"]
        operacao = lote["operacoes"][indice]
        acao = lote["acao"]
        if acao == "criar":
            return self._pedir_criacao(
                operacao["entrada"],
                aviso=aviso,
                sobreposicoes=operacao.get("sobreposicoes"),
                resumo_recurrence=operacao.get("resumo_recurrence"),
            )

        formulario = _cartao_da_operacao(operacao)
        if aviso:
            formulario["aviso"] = aviso
        total = len(lote["operacoes"])
        if total > 1:
            formulario["lote"] = {"atual": indice + 1, "total": total}
        if indice == 0 and lote.get("nao_encontrados"):
            formulario["nao_encontrados"] = list(lote["nao_encontrados"])
        evento = operacao["evento"]
        inicio = datetime.fromisoformat(evento["inicio"])
        fim = datetime.fromisoformat(evento["fim"])
        quando = f"{inicio:%d/%m/%Y} às {inicio:%H:%M}"
        if inicio.date() == fim.date():
            quando += f"–{fim:%H:%M}"
        verbo = "edição" if acao == "editar" else "exclusão"
        return {
            "status": "confirmacao",
            "acao": acao,
            "mensagem": (
                f"Confirma a {verbo} de '{evento['titulo']}' em {quando}? "
                "Confira os dados no cartão e confirme."
            ),
            "formulario": formulario,
        }

    def _avancar_lote(self, lote: dict, evento_processado: dict | None = None) -> dict:
        if evento_processado is not None:
            lote["eventos"].append(evento_processado)
        lote["indice"] += 1
        if lote["indice"] < len(lote["operacoes"]):
            self.lote_pendente = lote
            return self._pedir_confirmacao_lote(lote)

        self.lote_pendente = None
        eventos = lote["eventos"]
        falhas = lote["falhas"]
        cancelados = lote["cancelados"]
        nao_encontrados = lote.get("nao_encontrados") or []
        total = len(lote["operacoes"])
        if eventos and (falhas or cancelados or nao_encontrados):
            status = "parcial"
        elif eventos:
            status = "sucesso"
        elif cancelados and not falhas:
            status = "cancelado"
        else:
            status = "erro"

        verbos = {"criar": "criados", "editar": "editados", "excluir": "excluídos"}
        if status == "sucesso":
            mensagem = f"{len(eventos)} eventos {verbos[lote['acao']]} com sucesso."
        elif status == "cancelado":
            mensagem = f"Nenhum evento foi alterado; {len(cancelados)} cancelados."
        elif eventos and not (falhas or cancelados):
            mensagem = f"{len(eventos)} de {total + len(nao_encontrados)} eventos {verbos[lote['acao']]}."
        else:
            processados = len(eventos) + len(falhas)
            mensagem = f"{processados} de {total} eventos processados."
            if cancelados:
                mensagem += f" {len(cancelados)} não foram confirmados."
            if falhas:
                mensagem += " Falhas: " + "; ".join(
                    f"{falha['titulo']}: {falha['mensagem']}" for falha in falhas
                )
        if nao_encontrados:
            mensagem += f" Não encontrei: {_texto_nao_encontrados(nao_encontrados)}."
        return {
            "status": status,
            "acao": lote["acao"],
            "mensagem": mensagem,
            "dados": {"eventos": eventos, "falhas": falhas, "cancelados": cancelados,
                      "nao_encontrados": nao_encontrados},
        }

    def _confirmar_lote(
        self, confirmado: bool, valores: dict | None = None
    ) -> dict:
        lote = self.lote_pendente
        if not isinstance(lote, dict):
            return {"status": "erro", "acao": "confirmar", "mensagem": "Não há lote aguardando confirmação."}

        operacao = lote["operacoes"][lote["indice"]]
        acao = lote["acao"]
        original = operacao.get("evento", operacao["entrada"])
        titulo = original.get("titulo") or original.get("titulo_evento") or "Evento"
        if not confirmado:
            lote["cancelados"].append({"titulo": titulo})
            return self._avancar_lote(lote)

        entrada = operacao["entrada"]
        if acao == "criar" and valores:
            corrigido, motivo = self._evento_corrigido(entrada, valores)
            if motivo:
                return self._pedir_confirmacao_lote(lote, aviso=motivo)
            entrada = operacao["entrada"] = corrigido
            if "recurrence_config" in valores:
                _, operacao["resumo_recurrence"], _ = _validar_e_resumir_recurrence(
                    corrigido["recurrence"],
                    datetime.fromisoformat(corrigido["inicio"]),
                    datetime.fromisoformat(corrigido["fim"]),
                )
        elif acao == "editar" and valores:
            try:
                inicio, fim = _horarios_do_cartao(valores)
                if inicio <= datetime.now(config.FUSO):
                    raise ValueError("Esse horário já passou.")
                if not _horario_acordado(inicio, fim):
                    raise ValueError(
                        f"Esse horário cai no seu sono ({config.HORARIO_DORMIR:%H:%M} às "
                        f"{config.HORARIO_ACORDAR:%H:%M})."
                    )
                dados_edicao = {**entrada, "inicio": inicio.isoformat(), "fim": fim.isoformat()}
                if "recurrence_config" in valores:
                    recurrence, _, erro = _recurrence_da_configuracao_cartao(
                        valores["recurrence_config"], inicio, fim
                    )
                    if erro or recurrence is None:
                        raise ValueError(erro or "Não foi possível validar a recorrência.")
                    dados_edicao["recurrence"] = recurrence
                entrada = PedidoEdicao.model_validate(
                    dados_edicao
                ).model_dump(mode="json", exclude_none=True)
                operacao["entrada"] = entrada
            except ValidationError as erro:
                aviso = erro.errors()[0].get("msg", "Dados inválidos.").removeprefix("Value error, ")
                return self._pedir_confirmacao_lote(lote, aviso=aviso)
            except ValueError as erro:
                return self._pedir_confirmacao_lote(lote, aviso=str(erro))

        if acao == "editar":
            inicio = entrada.get("inicio", operacao["evento"]["inicio"])
            fim = entrada.get("fim", operacao["evento"]["fim"])
            conflitos = self.sobreposicoes(
                inicio, fim, ignorar_id=operacao["evento"]["id"]
            )
            conflitos = conflitos or []
            if any(
                conflito not in (operacao.get("sobreposicoes") or [])
                for conflito in conflitos
            ):
                operacao["entrada"] = entrada
                operacao["sobreposicoes"] = conflitos
                return self._pedir_confirmacao_lote(lote)
        elif acao == "criar":
            conflitos = self.sobreposicoes(entrada["inicio"], entrada["fim"])
            if conflitos is None:
                lote["falhas"].append({
                    "titulo": titulo,
                    "mensagem": "Não consegui consultar sua agenda para esse horário.",
                })
                return self._avancar_lote(lote)
            if any(
                conflito not in (operacao.get("sobreposicoes") or [])
                for conflito in conflitos
            ):
                operacao["entrada"] = entrada
                operacao["sobreposicoes"] = conflitos
                return self._pedir_confirmacao_lote(lote)

        agente = {"criar": self.criador, "editar": self.editor, "excluir": self.excluidor}[acao]
        try:
            if acao == "criar":
                PedidoCriacao.model_validate(entrada)
            resposta = agente.executar_json(entrada)
        except Exception as erro:
            lote["falhas"].append({"titulo": titulo, "mensagem": str(erro)})
            return self._avancar_lote(lote)

        if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
            detalhe = resposta.get("erro") if isinstance(resposta, dict) else None
            mensagem = (
                detalhe.get("mensagem")
                if isinstance(detalhe, dict)
                else "Falha desconhecida."
            )
            lote["falhas"].append({"titulo": titulo, "mensagem": mensagem})
            return self._avancar_lote(lote)

        if acao == "excluir":
            evento = operacao["evento"]
        else:
            dados = resposta.get("dados")
            evento = dados.get("evento") if isinstance(dados, dict) else None
            if not isinstance(evento, dict):
                lote["falhas"].append({
                    "titulo": titulo,
                    "mensagem": "A API não devolveu os dados do evento.",
                })
                return self._avancar_lote(lote)
        return self._avancar_lote(lote, evento)

    def _preparar_criacoes(self, dados: dict | None, pedido: str) -> dict:
        if not isinstance(dados, dict):
            return {
                "status": "esclarecimento",
                "acao": "esclarecer",
                "mensagem": "Informe título, data, início e término em um novo pedido completo.",
            }

        em_lote = "eventos" in dados
        if em_lote:
            if set(dados) != {"eventos"} or not isinstance(dados["eventos"], list) or not dados["eventos"]:
                return {
                    "status": "esclarecimento",
                    "acao": "esclarecer",
                    "mensagem": "Informe uma lista não vazia de eventos para criar.",
                }
            pedidos = dados["eventos"]
        else:
            pedidos = [dados]

        eventos: list[dict] = []
        sobreposicoes_criacao: list[dict] = []
        recorrencia_mencionada = _PEDIDO_RECORRENCIA.search(_normalizar(pedido)) is not None
        for indice, item in enumerate(pedidos, start=1):
            obrigatorios = {"titulo", "inicio", "fim"}
            if (
                not isinstance(item, dict)
                or not obrigatorios.issubset(item)
                or set(item) - obrigatorios - {"recurrence"}
            ):
                return {
                    "status": "esclarecimento",
                    "acao": "esclarecer",
                    "mensagem": (
                        f"Informe título, data, início e término do evento {indice}."
                    ),
                }
            recurrence_bruta = item.get("recurrence")
            recorrencia_pedida_item = recorrencia_mencionada or bool(recurrence_bruta)
            if recorrencia_pedida_item:
                data_inicio_pedida, erro_data_inicio = _data_inicio_recurrencia(
                    pedido, datetime.now(config.FUSO)
                )
                if erro_data_inicio:
                    return {
                        "status": "esclarecimento",
                        "acao": "esclarecer",
                        "mensagem": erro_data_inicio,
                    }
                if data_inicio_pedida is not None:
                    try:
                        inicio_modelo = datetime.fromisoformat(item["inicio"])
                        fim_modelo = datetime.fromisoformat(item["fim"])
                        if isinstance(recurrence_bruta, list):
                            recurrence_bruta = _com_dia_mensal(recurrence_bruta, inicio_modelo.day)
                            item = {**item, "recurrence": recurrence_bruta}
                        deslocamento_data = data_inicio_pedida - inicio_modelo.date()
                        if deslocamento_data:
                            item = {
                                **item,
                                "inicio": (inicio_modelo + timedelta(days=deslocamento_data.days)).isoformat(),
                                "fim": (fim_modelo + timedelta(days=deslocamento_data.days)).isoformat(),
                            }
                    except (TypeError, ValueError):
                        return {
                            "status": "esclarecimento",
                            "acao": "esclarecer",
                            "mensagem": (
                                f"Informe uma data e horários válidos para o evento {indice}."
                            ),
                        }
            if recurrence_bruta is None and recorrencia_mencionada:
                try:
                    inicio_modelo = datetime.fromisoformat(item["inicio"])
                    fim_modelo = datetime.fromisoformat(item["fim"])
                    recurrence_bruta, _, erro_recurrence = _interpretar_recurrence(
                        pedido, inicio_modelo, fim_modelo
                    )
                except (TypeError, ValueError):
                    recurrence_bruta, erro_recurrence = None, None
                if erro_recurrence or recurrence_bruta is None:
                    return {
                        "status": "esclarecimento",
                        "acao": "esclarecer",
                        "mensagem": (
                            "Não consegui entender a recorrência. "
                            f"{erro_recurrence or 'Informe se ela é diária, semanal ou mensal.'}"
                        ),
                    }
                item = {**item, "recurrence": recurrence_bruta}
            if (
                isinstance(recurrence_bruta, list)
                and all(isinstance(linha, str) for linha in recurrence_bruta)
            ):
                try:
                    inicio_bruto = datetime.fromisoformat(item["inicio"])
                    fim_bruto = datetime.fromisoformat(item["fim"])
                    inicio_alinhado = _primeiro_inicio_recurrencia_semanal(
                        inicio_bruto, recurrence_bruta
                    )
                    if inicio_alinhado.date() != inicio_bruto.date():
                        deslocamento = inicio_alinhado - inicio_bruto
                        item = {
                            **item,
                            "inicio": inicio_alinhado.isoformat(),
                            "fim": (fim_bruto + deslocamento).isoformat(),
                        }
                    inicio_diario, fim_diario = _primeiro_inicio_recurrencia_diaria_futura(
                        datetime.fromisoformat(item["inicio"]),
                        datetime.fromisoformat(item["fim"]),
                        recurrence_bruta,
                        datetime.now(config.FUSO),
                    )
                    if inicio_diario != datetime.fromisoformat(item["inicio"]):
                        item = {
                            **item,
                            "inicio": inicio_diario.isoformat(),
                            "fim": fim_diario.isoformat(),
                        }
                    inicio_futuro, fim_futuro = _primeiro_inicio_futuro(
                        datetime.fromisoformat(item["inicio"]),
                        datetime.fromisoformat(item["fim"]),
                        recurrence_bruta,
                        datetime.now(config.FUSO),
                    )
                    if inicio_futuro != datetime.fromisoformat(item["inicio"]):
                        item = {
                            **item,
                            "inicio": inicio_futuro.isoformat(),
                            "fim": fim_futuro.isoformat(),
                        }
                except (KeyError, TypeError, ValueError):
                    return {
                        "status": "esclarecimento",
                        "acao": "esclarecer",
                        "mensagem": (
                            f"Informe uma data e horários válidos para o evento {indice}."
                        ),
                    }
            try:
                datetime.fromisoformat(item["inicio"])
                datetime.fromisoformat(item["fim"])
                evento = PedidoCriacao.model_validate(item).model_dump(
                    mode="json", exclude_none=True
                )
            except ValidationError as erro:
                detalhe = erro.errors(include_url=False, include_context=False)[0].get(
                    "msg", "Dados inválidos."
                )
                return {
                    "status": "esclarecimento",
                    "acao": "esclarecer",
                    "mensagem": detalhe.removeprefix("Value error, "),
                }
            except (ValueError, TypeError, KeyError):
                return {
                    "status": "esclarecimento",
                    "acao": "esclarecer",
                    "mensagem": (
                        "Não entendi o título, o dia ou os horários do evento. "
                        "Envie um novo pedido completo."
                    ),
                }

            inicio = datetime.fromisoformat(evento["inicio"])
            fim = datetime.fromisoformat(evento["fim"])
            recurrence_modelo = item.get("recurrence")
            recorrencia_pedida = recorrencia_mencionada or bool(recurrence_modelo)
            resumo_recurrence = None
            if recorrencia_pedida:
                if recurrence_modelo is not None:
                    if not isinstance(recurrence_modelo, list) or not all(
                        isinstance(linha, str) for linha in recurrence_modelo
                    ):
                        return {
                            "status": "esclarecimento",
                            "acao": "esclarecer",
                            "mensagem": "A recorrência interpretada está inválida. Informe os dias e a data final.",
                        }
                    data_limite_solicitada, erro_limite = _data_limite_recurrencia(
                        pedido,
                        inicio.date(),
                        permitir_duracao_diaria=any(
                            re.search(
                                r"(?:^|;)FREQ=DAILY(?:;|$)",
                                linha.partition(":")[2].upper(),
                            )
                            for linha in recurrence_modelo
                            if linha.upper().startswith("RRULE:")
                        ),
                    )
                    if erro_limite:
                        return {
                            "status": "esclarecimento",
                            "acao": "esclarecer",
                            "mensagem": erro_limite,
                        }
                    # Regra vinda pronta da LLM: a mesma checagem do caminho em que o
                    # código interpreta a recorrência ("toda terça por 3 semanas").
                    if data_limite_solicitada is None and _duracao_sem_data_final(
                        _normalizar(pedido)
                    ):
                        return {
                            "status": "esclarecimento",
                            "acao": "esclarecer",
                            "mensagem": _PECA_DATA_FINAL,
                        }
                    recurrence_modelo, _, erro_recurrence = (
                        _validar_e_resumir_recurrence(
                            recurrence_modelo,
                            inicio,
                            fim,
                            data_limite_solicitada,
                        )
                    )
                    recurrence = recurrence_modelo
                    resumo_recurrence = None
                else:
                    recurrence, resumo_recurrence, erro_recurrence = (
                        _interpretar_recurrence(pedido, inicio, fim)
                    )
                if erro_recurrence or recurrence is None:
                    return {
                        "status": "esclarecimento",
                        "acao": "esclarecer",
                        "mensagem": (
                            "Não consegui entender a recorrência. "
                            f"{erro_recurrence or 'Informe se ela é diária, semanal ou mensal.'}"
                        ),
                    }
                inicio_ajustado = _primeiro_inicio_recurrencia_semanal(inicio, recurrence)
                if inicio_ajustado.date() != inicio.date():
                    data_limite, erro_limite = _data_limite_recurrencia(
                        pedido,
                        inicio.date(),
                        permitir_duracao_diaria=any(
                            re.search(
                                r"(?:^|;)FREQ=DAILY(?:;|$)",
                                linha.partition(":")[2].upper(),
                            )
                            for linha in recurrence
                            if linha.upper().startswith("RRULE:")
                        ),
                    )
                    if erro_limite:
                        return {
                            "status": "esclarecimento",
                            "acao": "esclarecer",
                            "mensagem": erro_limite,
                        }
                    if data_limite is not None and inicio_ajustado.date() > data_limite:
                        return {
                            "status": "esclarecimento",
                            "acao": "esclarecer",
                            "mensagem": (
                                "A data final da recorrência é anterior ao primeiro dia "
                                "da semana solicitado."
                            ),
                        }
                    deslocamento = inicio_ajustado - inicio
                    inicio, fim = inicio_ajustado, fim + deslocamento
                    evento["inicio"] = inicio.isoformat()
                    evento["fim"] = fim.isoformat()
                if recurrence_modelo is not None:
                    recurrence, resumo_recurrence, erro_recurrence = (
                        _validar_e_resumir_recurrence(
                            recurrence,
                            inicio,
                            fim,
                            data_limite_solicitada,
                        )
                    )
                    if erro_recurrence or recurrence is None:
                        return {
                            "status": "esclarecimento",
                            "acao": "esclarecer",
                            "mensagem": (
                                "Não consegui validar a recorrência. "
                                f"{erro_recurrence or 'Informe a frequência e a data final.'}"
                            ),
                        }
                elif inicio_ajustado.date() != datetime.fromisoformat(
                    item["inicio"]
                ).date():
                    resumo_recurrence = (
                        f"{resumo_recurrence}, a partir de {inicio:%d/%m/%Y}"
                    )
                evento["recurrence"] = recurrence
            elif evento.get("recurrence"):
                return {
                    "status": "esclarecimento",
                    "acao": "esclarecer",
                    "mensagem": (
                        "Não consegui identificar uma recorrência no pedido. "
                        "Informe se o evento deve se repetir diariamente, semanalmente ou mensalmente."
                    ),
                }

            try:
                PedidoCriacao.model_validate(evento)
            except ValidationError as erro:
                detalhe = erro.errors(include_url=False, include_context=False)[0].get(
                    "msg", "Dados inválidos."
                )
                return {
                    "status": "esclarecimento",
                    "acao": "esclarecer",
                    "mensagem": detalhe.removeprefix("Value error, "),
                }
            if not _horario_acordado(inicio, fim):
                return {
                    "status": "erro",
                    "acao": "criar",
                    "mensagem": (
                        "Não é possível criar eventos durante o sono "
                        f"({config.HORARIO_DORMIR:%H:%M} às "
                        f"{config.HORARIO_ACORDAR:%H:%M}). Nenhum evento foi criado."
                    ),
                }
            conflitos = self.sobreposicoes(evento["inicio"], evento["fim"])
            if conflitos is None:
                return {
                    "status": "erro",
                    "acao": "criar",
                    "mensagem": "Não consegui consultar sua agenda para esse horário. Nenhum evento foi criado.",
                }
            if em_lote:
                evento["_sobreposicoes"] = conflitos
                dias_inteiros = self._dias_inteiros_no_periodo(inicio, fim)
                if dias_inteiros:
                    titulos_dia_inteiro = {
                        dia["titulo"] for dia in dias_inteiros
                    }
                    outros_conflitos = [
                        conflito for conflito in conflitos
                        if conflito.get("titulo") not in titulos_dia_inteiro
                    ]
                    if outros_conflitos:
                        return {
                            "status": "erro",
                            "acao": "criar",
                            "mensagem": (
                                f"O horário de '{evento['titulo']}' também se sobrepõe "
                                "a outro compromisso. Nenhum evento do lote foi criado."
                            ),
                        }
            else:
                sobreposicoes_criacao = conflitos
            if resumo_recurrence:
                evento["_resumo_recurrence"] = resumo_recurrence
            eventos.append(evento)

        if not em_lote:
            evento = eventos[0]
            resumo_recurrence = evento.pop("_resumo_recurrence", None)
            self.evento_pendente = evento
            self.resumo_recurrence_pendente = resumo_recurrence
            self.sobreposicoes_mostradas = sobreposicoes_criacao
            inicio = datetime.fromisoformat(evento["inicio"])
            fim = datetime.fromisoformat(evento["fim"])
            self.dias_inteiros_do_evento = self._dias_inteiros_no_periodo(inicio, fim)
            if self.dias_inteiros_do_evento:
                titulos_dia_inteiro = {
                    dia["titulo"] for dia in self.dias_inteiros_do_evento
                }
                outros_conflitos = [
                    conflito
                    for conflito in sobreposicoes_criacao
                    if conflito.get("titulo") not in titulos_dia_inteiro
                ]
                if outros_conflitos:
                    self.evento_pendente = None
                    self.resumo_recurrence_pendente = None
                    return {
                        "status": "erro",
                        "acao": "criar",
                        "mensagem": (
                            "O horário também se sobrepõe a outro compromisso. "
                            "Escolha outro horário; nenhum evento foi criado."
                        ),
                    }
                resumo_dias = _resumo_dos_dias(self.dias_inteiros_do_evento)
                recorrencia = (
                    f" A recorrência é: {resumo_recurrence}."
                    if resumo_recurrence
                    else ""
                )
                mensagem = (
                    f"{_aviso_dia_inteiro(resumo_dias)}\n\n"
                    f"Quer agendar **{evento['titulo']}** no dia {inicio:%d/%m/%Y}, "
                    f"das {inicio:%H:%M} às {fim:%H:%M}, **mesmo assim**?"
                    f"{recorrencia} Responda 'sim' ou 'não'."
                )
                return {
                    "status": "confirmacao",
                    "acao": "criar",
                    "permissao_dia_inteiro": True,
                    "dias_ocupados": resumo_dias,
                    "mensagem": mensagem,
                }
            return self._pedir_criacao(
                evento,
                sobreposicoes=sobreposicoes_criacao,
                resumo_recurrence=resumo_recurrence,
            )

        operacoes = []
        for evento in eventos:
            resumo_recurrence = evento.pop("_resumo_recurrence", None)
            sobreposicoes = evento.pop("_sobreposicoes", [])
            operacoes.append({
                "entrada": evento,
                "resumo_recurrence": resumo_recurrence,
                "sobreposicoes": sobreposicoes,
            })
        self.lote_pendente = {
            "acao": "criar",
            "operacoes": operacoes,
            "indice": 0,
            "eventos": [],
            "falhas": [],
            "cancelados": [],
        }
        return self._pedir_confirmacao_lote(self.lote_pendente)
    def _evento_corrigido(self, evento: dict, valores: dict) -> tuple[dict, str | None]:
        """O evento com o dia e o horário do cartão, ou o motivo de não servir."""
        try:
            inicio, fim = _horarios_do_cartao(valores)
            dados_corrigidos = {**evento, "inicio": inicio.isoformat(), "fim": fim.isoformat()}
            if "recurrence_config" in valores:
                recurrence, _, erro = _recurrence_da_configuracao_cartao(
                    valores["recurrence_config"], inicio, fim
                )
                if erro or recurrence is None:
                    return evento, erro or "Não foi possível validar a recorrência."
                dados_corrigidos["recurrence"] = recurrence
            corrigido = PedidoCriacao.model_validate(
                dados_corrigidos
            ).model_dump(mode="json", exclude_none=True)
        except ValidationError as erro:
            return evento, erro.errors()[0].get("msg", "Dados inválidos.").removeprefix("Value error, ")
        except ValueError as erro:
            return evento, str(erro)
        inicio = datetime.fromisoformat(corrigido["inicio"])
        fim = datetime.fromisoformat(corrigido["fim"])
        if not _horario_acordado(inicio, fim):
            return evento, (f"Esse horário cai no seu sono ({config.HORARIO_DORMIR:%H:%M} às "
                            f"{config.HORARIO_ACORDAR:%H:%M}).")
        # Sobreposição não impede: confirmar_evento avisa e a pessoa decide.
        return corrigido, None

    @staticmethod
    def _pedir_criacao(
        evento: dict,
        aviso: str | None = None,
        sobreposicoes: list[dict] | None = None,
        resumo_recurrence: str | None = None,
    ) -> dict:
        """Prévia da criação: texto com "sim"/"não" (CLI) e o cartão editável (chat).

        ``sobreposicoes``: eventos que já ocupam parte do horário; não impedem,
        a pessoa decide se agenda mesmo assim.
        """
        inicio = datetime.fromisoformat(evento["inicio"])
        fim = datetime.fromisoformat(evento["fim"])
        repeticao = f" ({resumo_recurrence})" if resumo_recurrence else ""
        mensagem = (f"Confirma a criação de '{evento['titulo']}'{repeticao} "
                    f"no dia {inicio:%d/%m/%Y}, das {inicio:%H:%M} às {fim:%H:%M}? "
                    "Responda 'sim' ou 'não'.")
        if aviso:
            mensagem = f"{aviso} Escolha outro dia ou horário. {mensagem}"
        if sobreposicoes:
            mensagem = f"{_texto_sobreposicoes(sobreposicoes)} {mensagem}"
        recurrence_config = None
        if evento.get("recurrence"):
            recurrence_config = _configuracao_recurrence_cartao(
                evento["recurrence"], inicio, fim
            )
        formulario = {"acao": "criar", "titulo": evento["titulo"],
                      "inicio": evento["inicio"], "fim": evento["fim"], "aviso": aviso,
                      "sobreposicoes": sobreposicoes or [],
                      "resumo_recurrence": resumo_recurrence}
        if recurrence_config:
            formulario["recurrence_config"] = recurrence_config
        return {"status": "confirmacao", "acao": "criar", "mensagem": mensagem,
                "formulario": formulario}

    def _consultar(self, tipo: str, entrada: dict) -> dict:
        """Consulta a agenda no período (livres, eventos ou conflitos) e formata a resposta."""
        try:
            if tipo == "eventos":
                resposta = self.visualizador.executar_json(entrada, incluir_ocupados=True)
            elif tipo == "conflitos":
                resposta = self.visualizador.executar_json(
                    entrada, incluir_ocupados=True, incluir_conflitos=True
                )
            else:
                resposta = self.visualizador.executar_json(entrada)
        except Exception as erro:
            return {"status": "erro", "acao": "visualizar", "mensagem": f"Falha ao consultar a agenda: {erro}"}
        if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
            detalhe = resposta.get("erro") if isinstance(resposta, dict) else None
            mensagem = detalhe.get("mensagem") if isinstance(detalhe, dict) else "Falha desconhecida."
            return {"status": "erro", "acao": "visualizar", "mensagem": f"Não foi possível consultar a agenda: {mensagem}"}
        try:
            if tipo == "eventos":
                comeco, termino = (
                    momento if momento.tzinfo else momento.replace(tzinfo=config.FUSO)
                    for momento in (datetime.fromisoformat(entrada["inicio"]),
                                    datetime.fromisoformat(entrada["fim"]))
                )
                fixos = horarios_fixos.sobrepostos(comeco, termino)
                mensagem, eventos = _formatar_eventos(resposta, fixos)
                return {"status": "sucesso", "acao": "visualizar",
                        "mensagem": mensagem,
                        "dados": {"eventos": eventos, "horarios_fixos": fixos}}
            if tipo == "conflitos":
                mensagem, conflitos = _formatar_conflitos(resposta)
                return {"status": "sucesso", "acao": "visualizar",
                        "mensagem": mensagem, "dados": {"conflitos": conflitos}}
            return {"status": "sucesso", "acao": "visualizar",
                    "mensagem": _formatar_horarios(resposta), "dados": resposta["dados"]}
        except (KeyError, TypeError, ValueError) as erro:
            return {"status": "erro", "acao": "visualizar", "mensagem": f"Resposta inesperada: {erro}"}

    @staticmethod
    def _pedir_consulta(consulta: dict, aviso: str | None = None) -> dict:
        """Cartão da consulta: o período entendido, editável, antes de consultar."""
        inicio = datetime.fromisoformat(consulta["inicio"])
        fim = datetime.fromisoformat(consulta["fim"])
        mensagem = (f"Confirma a consulta de {consulta['inicio'][:10]} {inicio:%H:%M} "
                    f"a {consulta['fim'][:10]} {fim:%H:%M}? Responda 'sim' ou 'não'.")
        if aviso:
            mensagem = f"{aviso} {mensagem}"
        return {"status": "confirmacao", "acao": "visualizar", "mensagem": mensagem,
                "formulario": {"acao": "visualizar", "tipo": consulta["tipo"],
                               "inicio": consulta["inicio"], "fim": consulta["fim"], "aviso": aviso}}

    def confirmar_consulta(self, confirmado: bool, valores: dict | None = None) -> dict:
        """Consulta a agenda no período do cartão (ou desiste da consulta)."""
        consulta = self.consulta_pendente
        if consulta is None:
            return {"status": "erro", "acao": "visualizar", "mensagem": "Não existe consulta aguardando confirmação."}
        if not confirmado:
            self.consulta_pendente = None
            return {"status": "cancelado", "acao": "visualizar", "mensagem": "Consulta cancelada."}
        entrada = {"inicio": consulta["inicio"], "fim": consulta["fim"]}
        if valores:
            try:
                inicio, fim = _horarios_do_cartao(valores)
                entrada = PedidoVisualizacao.model_validate(
                    {"inicio": inicio.isoformat(), "fim": fim.isoformat()}
                ).model_dump(mode="json", exclude_none=True)
            except ValidationError as erro:
                aviso = erro.errors()[0].get("msg", "Período inválido.").removeprefix("Value error, ")
                return self._pedir_consulta(consulta, aviso=aviso)
            except ValueError as erro:
                return self._pedir_consulta(consulta, aviso=str(erro))
        self.consulta_pendente = None
        return self._consultar(consulta["tipo"], entrada)

    def _localizar_evento(self, dados: dict, acao: str) -> tuple[dict | None, dict | None]:
        """Localiza um evento pelo título e dia antes de propor uma alteração."""
        titulo = dados.get("titulo_evento")
        dia_texto = dados.get("data_evento")
        if not isinstance(titulo, str) or not titulo.strip():
            return None, {"status": "esclarecimento", "acao": "esclarecer",
                          "mensagem": "Informe o título do evento que deseja alterar ou excluir."}
        try:
            dia = date.fromisoformat(dia_texto)
            if dia.isoformat() != dia_texto:
                raise ValueError()
        except (ValueError, TypeError):
            return None, {"status": "esclarecimento", "acao": "esclarecer",
                          "mensagem": "Informe a data do evento que deseja alterar ou excluir."}

        try:
            resposta = self.visualizador.executar_json(
                {
                    "inicio": datetime.combine(dia, time.min, tzinfo=config.FUSO).isoformat(),
                    "fim": datetime.combine(dia + timedelta(days=1), time.min, tzinfo=config.FUSO).isoformat(),
                },
                incluir_ocupados=True,
            )
        except Exception as erro:
            return None, {"status": "erro", "acao": "visualizar",
                          "mensagem": f"Falha ao localizar o evento na agenda: {erro}"}

        if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
            detalhe = resposta.get("erro") if isinstance(resposta, dict) else None
            mensagem = detalhe.get("mensagem") if isinstance(detalhe, dict) else "Falha desconhecida."
            return None, {"status": "erro", "acao": "visualizar",
                          "mensagem": f"Não foi possível consultar os eventos: {mensagem}"}

        dados_resposta = resposta.get("dados")
        ocupados = dados_resposta.get("ocupados") if isinstance(dados_resposta, dict) else None
        if not isinstance(ocupados, list):
            return None, {"status": "erro", "acao": "visualizar",
                          "mensagem": "A agenda não devolveu uma lista válida de eventos."}

        eventos = [
            evento for evento in ocupados
            if isinstance(evento, dict)
            and evento.get("tipo") in ("evento", "dia_inteiro")
            and str(evento.get("inicio", ""))[:10] == dia.isoformat()
        ]
        titulo_normalizado = _normalizar(titulo.strip())
        candidatos = [
            evento for evento in eventos
            if isinstance(evento.get("titulo"), str)
            and _normalizar(evento["titulo"].strip()) == titulo_normalizado
        ]
        hora = dados.get("hora_evento")
        if hora is not None:
            if not isinstance(hora, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", hora):
                return None, {"status": "esclarecimento", "acao": "esclarecer",
                              "mensagem": "Informe o horário de início do evento no formato HH:MM."}
            candidatos = [
                evento for evento in candidatos
                if str(evento.get("inicio", ""))[11:16] == hora
            ]

        if len(candidatos) == 1:
            evento = candidatos[0]
            return {
                "id": evento.get("id"),
                "titulo": evento.get("titulo"),
                "inicio": evento.get("inicio"),
                "fim": evento.get("fim"),
                "recurring_event_id": evento.get("recurring_event_id"),
                "original_start_time": evento.get("original_start_time"),
            }, None

        if candidatos:
            horarios_inicio = {
                str(evento.get("inicio", ""))[11:16]
                for evento in candidatos
            }
            if (
                acao in ("editar", "excluir")
                and len(horarios_inicio) == 1
                and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", next(iter(horarios_inicio)))
            ):
                return None, {
                    "status": "indisponivel",
                    "acao": acao,
                    "encerrar_conversa": True,
                    "mensagem": (
                        f"O agente não é capaz de {acao} mais de um evento com o mesmo título "
                        "e horário de início. Faça essa operação pelo painel."
                    ),
                }
            opcoes = ", ".join(
                f"{evento.get('titulo')} às {str(evento.get('inicio', ''))[11:16]}"
                for evento in candidatos
            )
            mensagem = f"Encontrei mais de um evento com esse título nessa data ({opcoes}). Informe o horário de início."
        else:
            disponiveis = ", ".join(
                f"{evento.get('titulo')} às {str(evento.get('inicio', ''))[11:16]}"
                for evento in eventos
            )
            complemento = f" Eventos nessa data: {disponiveis}." if disponiveis else " Não há eventos nessa data."
            mensagem = f"Não encontrei '{titulo.strip()}' nessa data.{complemento} Confira o título e a data."
        return None, {"status": "esclarecimento", "acao": "esclarecer", "mensagem": mensagem}

    def _preparar_lote_operacoes(
        self, acao: str, dados: dict, pedido: str
    ) -> dict:
        itens = dados.get("eventos")
        chave_escopo = "escopo_edicao" if acao == "editar" else "escopo_exclusao"
        if (
            set(dados) - {"eventos", chave_escopo}
            or not isinstance(itens, list)
            or not itens
        ):
            return {
                "status": "esclarecimento",
                "acao": "esclarecer",
                "mensagem": "Informe uma lista válida de eventos para a operação.",
            }

        escopo_comum = (
            _interpretar_escopo_exclusao(pedido)
            if pedido
            else _normalizar_escopo_exclusao(dados.get(chave_escopo))
        )
        operacoes: list[dict] = []
        # Eventos do pedido que não foram localizados: os outros seguem, um
        # cartão por vez, e o usuário é avisado de quais ficaram de fora.
        nao_encontrados: list[dict] = []
        alvos_recorrentes_sem_escopo = False
        ids_edicao: set[str] = set()
        ids_exclusao_total: set[str] = set()

        for indice, item in enumerate(itens, start=1):
            if not isinstance(item, dict):
                return {
                    "status": "esclarecimento",
                    "acao": "esclarecer",
                    "mensagem": f"Os dados do evento {indice} estão inválidos.",
                }
            obrigatorios = {"titulo_evento", "data_evento"}
            opcionais = {"hora_evento"}
            if acao == "editar":
                obrigatorios.add("alteracoes")
            opcionais.add(chave_escopo)
            if not obrigatorios.issubset(item) or set(item) - obrigatorios - opcionais:
                return {
                    "status": "esclarecimento",
                    "acao": "esclarecer",
                    "mensagem": f"Informe os dados necessários do evento {indice}.",
                }

            alteracoes = None
            if acao == "editar":
                alteracoes_brutas = item.get("alteracoes")
                campos_validos = {
                    "titulo", "inicio", "fim", "descricao", "local", "recurrence",
                }
                if (
                    not isinstance(alteracoes_brutas, dict)
                    or not alteracoes_brutas
                    or set(alteracoes_brutas) - campos_validos
                ):
                    return {
                        "status": "esclarecimento",
                        "acao": "esclarecer",
                        "mensagem": f"Informe as alterações desejadas para o evento {indice}.",
                    }
                try:
                    pedido_edicao = PedidoEdicao.model_validate(
                        {"id": "alvo", **alteracoes_brutas}
                    )
                    alteracoes = pedido_edicao.model_dump(
                        mode="json", exclude={"id"}, exclude_none=True
                    )
                except ValidationError as erro:
                    detalhe = erro.errors(include_url=False, include_context=False)[0].get(
                        "msg", "Dados inválidos."
                    )
                    return {
                        "status": "esclarecimento",
                        "acao": "esclarecer",
                        "mensagem": detalhe.removeprefix("Value error, "),
                    }

            evento, erro = self._localizar_evento(item, acao)
            if erro:
                if erro.get("status") == "erro":
                    # Agenda indisponível: nada do lote é feito.
                    return erro
                nao_encontrados.append(_item_nao_encontrado(item, erro))
                continue
            if not evento or not isinstance(evento.get("id"), str) or not evento["id"]:
                nao_encontrados.append(_item_nao_encontrado(
                    item, {"mensagem": "o evento encontrado não tem um ID válido"}
                ))
                continue

            entrada = {"id": evento["id"], **(alteracoes or {})}
            if acao == "editar":
                if evento["id"] in ids_edicao:
                    return {
                        "status": "esclarecimento",
                        "acao": "esclarecer",
                        "mensagem": "O mesmo evento foi selecionado mais de uma vez. Revise a lista.",
                    }
                ids_edicao.add(evento["id"])
                if evento.get("recurring_event_id"):
                    escopo = escopo_comum
                    if not pedido and escopo is None:
                        escopo = _normalizar_escopo_exclusao(item.get(chave_escopo))
                    if escopo is None:
                        alvos_recorrentes_sem_escopo = True
                        operacoes.append({"evento": evento, "dados": item})
                        continue
                    erro_escopo = _aplicar_escopo_edicao(entrada, evento, escopo)
                    if erro_escopo:
                        return {"status": "esclarecimento", "acao": "esclarecer",
                                "mensagem": erro_escopo}
                    if escopo != "ocorrencia" and entrada["id"] in ids_edicao:
                        return {
                            "status": "esclarecimento",
                            "acao": "esclarecer",
                            "mensagem": "A mesma série foi selecionada mais de uma vez. Revise a lista.",
                        }
                    ids_edicao.add(entrada["id"])
            else:
                recorrente = bool(evento.get("recurring_event_id"))
                escopo = escopo_comum
                if not pedido and escopo is None:
                    escopo = _normalizar_escopo_exclusao(
                        item.get("escopo_exclusao")
                    )
                if recorrente and escopo is None:
                    alvos_recorrentes_sem_escopo = True
                    operacoes.append({"evento": evento, "dados": item})
                    continue
                if not recorrente:
                    escopo = "ocorrencia"
                entrada["escopo"] = escopo
                if escopo in ("todas", "esta_e_seguintes") and recorrente:
                    entrada["id"] = evento["recurring_event_id"]
                if escopo == "esta_e_seguintes":
                    inicio_original = evento.get("original_start_time")
                    if not inicio_original:
                        return {
                            "status": "erro",
                            "acao": acao,
                            "mensagem": (
                                "Não consegui identificar o início original de uma "
                                "ocorrência. Nenhuma alteração foi feita."
                            ),
                        }
                    entrada["inicio_original"] = inicio_original
                if escopo == "todas" and entrada["id"] in ids_exclusao_total:
                    continue
                if escopo == "todas":
                    ids_exclusao_total.add(entrada["id"])

            operacao = {"acao": acao, "entrada": entrada, "evento": evento}
            if acao == "editar" and ({"inicio", "fim"} & set(alteracoes or {})):
                inicio = entrada.get("inicio", evento["inicio"])
                fim = entrada.get("fim", evento["fim"])
                conflitos = self.sobreposicoes(
                    inicio, fim, ignorar_id=evento["id"]
                )
                operacao["sobreposicoes"] = conflitos or []
            operacoes.append(operacao)

        if not operacoes:
            verbo = "editar" if acao == "editar" else "excluir"
            return {
                "status": "esclarecimento",
                "acao": "esclarecer",
                "pedido": acao,
                "mensagem": (
                    f"Não encontrei nenhum dos eventos para {verbo}: "
                    f"{_texto_nao_encontrados(nao_encontrados)}. Confira os títulos e as datas."
                ),
                "dados": {"nao_encontrados": nao_encontrados},
            }

        if alvos_recorrentes_sem_escopo:
            self.exclusao_recorrente_pendente = {"acao": acao, "eventos": itens}
            return _pergunta_de_escopo(acao, lote=True)

        self.lote_pendente = {
            "acao": acao,
            "operacoes": operacoes,
            "indice": 0,
            "eventos": [],
            "falhas": [],
            "cancelados": [],
            "nao_encontrados": nao_encontrados,
        }
        return self._pedir_confirmacao_lote(self.lote_pendente)

    def _preparar_operacao_evento(
        self, acao: str, dados: dict | None, pedido: str = ""
    ) -> dict:
        """Resolve o alvo e deixa edição/exclusão aguardando confirmação."""
        if isinstance(dados, dict) and "eventos" in dados:
            return self._preparar_lote_operacoes(acao, dados, pedido)

        dados_esperados = {"titulo_evento", "data_evento"}
        dados_opcionais = {"hora_evento"}
        if acao == "editar":
            dados_esperados.add("alteracoes")
            dados_opcionais.add("escopo_edicao")
        elif acao == "excluir":
            dados_opcionais.add("escopo_exclusao")
        if acao == "editar" and isinstance(dados, dict):
            if not dados_esperados.issubset(dados) or set(dados) - dados_esperados - dados_opcionais:
                return {"status": "esclarecimento", "acao": "esclarecer",
                        "mensagem": "Informe o título e a data do evento, além dos campos que deseja alterar."}
            alteracoes = dados.get("alteracoes")
            campos_validos = {"titulo", "inicio", "fim", "descricao", "local", "recurrence"}
            if not isinstance(alteracoes, dict) or not alteracoes or set(alteracoes) - campos_validos:
                return {"status": "esclarecimento", "acao": "esclarecer",
                        "mensagem": "Diga quais informações do evento deseja alterar."}
            try:
                pedido_edicao = PedidoEdicao.model_validate({"id": "alvo", **alteracoes})
                alteracoes = pedido_edicao.model_dump(mode="json", exclude={"id"}, exclude_none=True)
            except ValidationError as erro:
                detalhe = erro.errors(include_url=False, include_context=False)[0].get("msg", "Dados inválidos.")
                return {"status": "esclarecimento", "acao": "esclarecer",
                        "mensagem": detalhe.removeprefix("Value error, ")}
            if not alteracoes:
                return {"status": "esclarecimento", "acao": "esclarecer",
                        "mensagem": "Diga quais informações do evento deseja alterar."}
            # "Mude todas as aulas de quarta..." já diz o escopo: sem botões depois.
            escopo_no_texto = _interpretar_escopo_exclusao(pedido) if pedido else None
            if escopo_no_texto:
                dados = {**dados, "escopo_edicao": escopo_no_texto}
        elif acao == "excluir" and isinstance(dados, dict):
            if not dados_esperados.issubset(dados) or set(dados) - dados_esperados - dados_opcionais:
                return {"status": "esclarecimento", "acao": "esclarecer",
                        "mensagem": "Informe o título e a data do evento que deseja excluir."}
            alteracoes = None
        else:
            return {"status": "esclarecimento", "acao": "esclarecer",
                    "mensagem": "Informe os dados do evento e as alterações desejadas."}

        if self.confirmar_visualizacao:
            # Chat web: antes de procurar, confirma qual evento (título, dia e hora).
            self.busca_pendente = {"acao": acao, "dados": dict(dados), "alteracoes": alteracoes}
            return self._pedir_busca(self.busca_pendente)
        return self._propor_operacao(acao, dados, alteracoes)

    @staticmethod
    def _pedir_busca(busca: dict, aviso: str | None = None) -> dict:
        """Cartão da busca: o evento que vai ser procurado, com dia e hora editáveis."""
        dados = busca["dados"]
        hora = dados.get("hora_evento")
        mensagem = (f"Vou procurar o evento '{dados['titulo_evento']}' no dia {dados['data_evento']}"
                    + (f" às {hora}" if hora else "") + ". Responda 'sim' ou 'não'.")
        if aviso:
            mensagem = f"{aviso} {mensagem}"
        return {"status": "confirmacao", "acao": busca["acao"], "mensagem": mensagem,
                "formulario": {"acao": "buscar", "operacao": busca["acao"], "titulo": dados["titulo_evento"],
                               "data": dados["data_evento"], "hora": hora, "aviso": aviso}}

    def confirmar_busca(self, confirmado: bool, valores: dict | None = None) -> dict:
        """Procura o evento do cartão (com o dia e a hora corrigidos) e propõe a edição/exclusão.

        ``valores``: {"data": "2026-12-03", "hora": "10:45" ou vazio (o dia todo)}.
        """
        busca = self.busca_pendente
        if busca is None:
            return {"status": "erro", "acao": "editar", "mensagem": "Não existe busca aguardando confirmação."}
        if not confirmado:
            self.busca_pendente = None
            return {"status": "cancelado", "acao": busca["acao"],
                    "mensagem": "Busca cancelada. Nenhuma alteração foi feita."}
        dados = dict(busca["dados"])
        if valores:
            data_texto = str(valores.get("data") or "")
            hora = str(valores.get("hora") or "")
            try:
                if date.fromisoformat(data_texto).isoformat() != data_texto:
                    raise ValueError
            except ValueError:
                return self._pedir_busca(busca, aviso="Escolha um dia válido.")
            if hora and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", hora):
                return self._pedir_busca(busca, aviso="Escolha uma hora válida ou deixe em branco.")
            dados["data_evento"] = data_texto
            if hora:
                dados["hora_evento"] = hora
            else:
                dados.pop("hora_evento", None)
        self.busca_pendente = None
        return self._propor_operacao(busca["acao"], dados, busca["alteracoes"])

    def _propor_operacao(self, acao: str, dados: dict, alteracoes: dict | None) -> dict:
        """Localiza o evento e deixa a edição/exclusão aguardando confirmação."""
        evento, erro = self._localizar_evento(dados, acao)
        if erro:
            return {**erro, "pedido": acao}
        if not evento or not isinstance(evento.get("id"), str) or not evento["id"]:
            return {"status": "erro", "acao": acao,
                    "mensagem": "O evento localizado não tem um ID válido. Nenhuma alteração foi feita."}
        chave = "escopo_edicao" if acao == "editar" else "escopo_exclusao"
        return self._propor_para_evento(
            acao, evento, alteracoes, _normalizar_escopo_exclusao(dados.get(chave))
        )

    def _propor_para_evento(
        self, acao: str, evento: dict, alteracoes: dict | None, escopo: str | None
    ) -> dict:
        """Evento já localizado: pede o escopo (se recorrente) e deixa aguardando confirmação.

        Edição e exclusão de evento recorrente usam os mesmos três escopos
        (botões "Só esta ocorrência", "Todas as ocorrências", "Esta e as seguintes").
        """
        recorrente = bool(evento.get("recurring_event_id"))
        if recorrente and escopo is None:
            self.exclusao_recorrente_pendente = {
                "acao": acao, "evento": evento, "alteracoes": alteracoes,
            }
            return _pergunta_de_escopo(acao, evento.get("titulo"))
        if acao == "excluir" and not recorrente:
            escopo = "ocorrencia"

        id_exclusao = evento["id"]
        entrada = {"id": id_exclusao, **(alteracoes or {})}
        if acao == "editar" and recorrente:
            erro_escopo = _aplicar_escopo_edicao(entrada, evento, escopo)
            if erro_escopo:
                if escopo == "ocorrencia" and "recurrence" in entrada:
                    # Mudar a regra só faz sentido na série: pergunta de novo.
                    self.exclusao_recorrente_pendente = {
                        "acao": acao, "evento": evento, "alteracoes": alteracoes,
                    }
                    return {"status": "esclarecimento", "acao": "esclarecer",
                            "mensagem": erro_escopo,
                            "quick_replies": OPCOES_DE_ESCOPO[1:]}
                return {"status": "erro", "acao": acao, "mensagem": erro_escopo}
        if acao == "excluir":
            recorrente = bool(evento.get("recurring_event_id"))
            if recorrente:
                entrada["escopo"] = escopo
            if escopo in ("todas", "esta_e_seguintes") and recorrente:
                id_exclusao = evento.get("recurring_event_id")
                if not isinstance(id_exclusao, str) or not id_exclusao:
                    return {"status": "erro", "acao": acao,
                            "mensagem": "Não consegui identificar a série recorrente. Nenhuma alteração foi feita."}
                entrada["id"] = id_exclusao
            if escopo == "esta_e_seguintes":
                original_start_time = evento.get("original_start_time")
                if not isinstance(original_start_time, str) or not original_start_time:
                    return {"status": "erro", "acao": acao,
                            "mensagem": "Não consegui identificar o início original desta ocorrência. Nenhuma alteração foi feita."}
                entrada["inicio_original"] = original_start_time
        self.operacao_pendente = {
            "acao": acao,
            "entrada": entrada,
            "evento": evento,
            "sobreposicoes": [],
        }
        if "inicio" in entrada:
            conflitos = self.sobreposicoes(entrada["inicio"], entrada["fim"], ignorar_id=evento["id"])
            self.operacao_pendente["sobreposicoes"] = conflitos or []
        dias_inteiros: list[dict] = []
        if acao == "editar" and ({"inicio", "fim"} & set(alteracoes or {})):
            # O novo horário cai num dia marcado como ocupado o dia inteiro? Pede permissão.
            try:
                novo_inicio = datetime.fromisoformat(entrada.get("inicio") or evento["inicio"])
                novo_fim = datetime.fromisoformat(entrada.get("fim") or evento["fim"])
            except (TypeError, ValueError):
                novo_inicio = novo_fim = None
            if novo_inicio and novo_fim and novo_inicio < novo_fim:
                dias_inteiros = self._dias_inteiros_no_periodo(novo_inicio, novo_fim, ignorar_id=evento["id"])
            self.operacao_pendente["dias_inteiros"] = dias_inteiros
        inicio = datetime.fromisoformat(evento["inicio"])
        fim = datetime.fromisoformat(evento["fim"])
        quando = f"{inicio:%d/%m/%Y}, às {inicio:%H:%M}"
        if fim.date() == inicio.date():
            quando += f"-{fim:%H:%M}"
        if acao == "excluir":
            if evento.get("recurring_event_id"):
                escopos = {
                    "ocorrencia": "somente esta ocorrência",
                    "todas": "todas as ocorrências da série",
                    "esta_e_seguintes": "esta ocorrência e todas as seguintes",
                }
                mensagem = (
                    f"Confirma excluir {escopos[escopo]} de '{evento['titulo']}' "
                    f"(a partir de {quando})? Responda 'sim' ou 'não'."
                )
            else:
                mensagem = (
                    f"Confirma a exclusão de '{evento['titulo']}' em {quando}? "
                    "Responda 'sim' ou 'não'."
                )
        else:
            descricao = []
            rotulos = {
                "titulo": "título", "inicio": "início", "fim": "fim",
                "descricao": "descrição", "local": "local", "recurrence": "recorrência",
            }
            for campo, valor in alteracoes.items():
                exibido = valor
                if campo in ("inicio", "fim"):
                    momento = datetime.fromisoformat(valor)
                    exibido = momento.strftime("%d/%m/%Y às %H:%M")
                descricao.append(f"{rotulos[campo]}: {exibido or '(vazio)'}")
            alvo = ""
            if entrada.get("escopo"):
                alvo = f" ({_TEXTO_DO_ESCOPO[entrada['escopo']]})"
            mensagem = (
                f"Confirma a edição de '{evento['titulo']}'{alvo} em {quando}? "
                f"Alterações: {'; '.join(descricao)}. Responda 'sim' ou 'não'."
            )
            if self.operacao_pendente["sobreposicoes"]:
                mensagem = f"{_texto_sobreposicoes(self.operacao_pendente['sobreposicoes'])} {mensagem}"
            if dias_inteiros:
                resumo = _resumo_dos_dias(dias_inteiros)
                mensagem = (
                    f"{_aviso_dia_inteiro(resumo)}\n\n"
                    f"Quer mover '{evento['titulo']}' para esse horário **mesmo assim**? "
                    f"Alterações: {'; '.join(descricao)}. Responda 'sim' ou 'não'."
                )
                return {"status": "confirmacao", "acao": acao, "mensagem": mensagem,
                        "permissao_dia_inteiro": True, "dias_ocupados": resumo}
        return {"status": "confirmacao", "acao": acao, "mensagem": mensagem,
                "formulario": _cartao_da_operacao(self.operacao_pendente)}

    def _confirmar_operacao_evento(self, confirmado: bool, valores: dict | None = None) -> dict:
        """Edita ou exclui o evento pendente.

        ``valores``: período corrigido e configurações de recorrência, quando
        exibidos na edição. Se não servirem, o cartão volta com o motivo.
        """
        operacao = self.operacao_pendente
        if confirmado and valores and operacao and operacao["acao"] == "editar":
            try:
                inicio, fim = _horarios_do_cartao(valores)
                if inicio <= datetime.now(config.FUSO):
                    raise ValueError("Esse horário já passou.")
                if not _horario_acordado(inicio, fim):
                    raise ValueError(f"Esse horário cai no seu sono ({config.HORARIO_DORMIR:%H:%M} às "
                                     f"{config.HORARIO_ACORDAR:%H:%M}).")
                dados_edicao = {
                    **operacao["entrada"],
                    "inicio": inicio.isoformat(),
                    "fim": fim.isoformat(),
                }
                if "recurrence_config" in valores:
                    recurrence, _, erro = _recurrence_da_configuracao_cartao(
                        valores["recurrence_config"], inicio, fim
                    )
                    if erro or recurrence is None:
                        raise ValueError(erro or "Não foi possível validar a recorrência.")
                    dados_edicao["recurrence"] = recurrence
                entrada = PedidoEdicao.model_validate(
                    dados_edicao
                ).model_dump(mode="json", exclude_none=True)
            except ValidationError as erro:
                aviso = erro.errors()[0].get("msg", "Dados inválidos.").removeprefix("Value error, ")
                return self._repetir_operacao(operacao, aviso)
            except ValueError as erro:
                return self._repetir_operacao(operacao, str(erro))
            if (entrada["inicio"], entrada["fim"]) != (operacao["entrada"].get("inicio"), operacao["entrada"].get("fim")):
                # Novo horário: avisa as sobreposições dele antes de salvar.
                conflitos = self.sobreposicoes(entrada["inicio"], entrada["fim"],
                                               ignorar_id=operacao["evento"]["id"])
                operacao = {**operacao, "entrada": entrada, "sobreposicoes": conflitos or []}
                self.operacao_pendente = operacao
                if conflitos:
                    return {"status": "confirmacao", "acao": "editar",
                            "mensagem": _texto_sobreposicoes(conflitos),
                            "formulario": _cartao_da_operacao(operacao)}
            operacao = {**operacao, "entrada": entrada}
        self.operacao_pendente = None
        if not confirmado:
            return {"status": "cancelado", "acao": operacao["acao"],
                    "mensagem": "Operação cancelada. Nenhuma alteração foi feita."}

        acao = operacao["acao"]
        agente = self.editor if acao == "editar" else self.excluidor
        try:
            resposta = agente.executar_json(operacao["entrada"])
        except Exception as erro:
            return {"status": "erro", "acao": acao, "mensagem": f"Falha ao {acao} o evento: {erro}"}
        if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
            detalhe = resposta.get("erro") if isinstance(resposta, dict) else None
            mensagem = detalhe.get("mensagem") if isinstance(detalhe, dict) else "Falha desconhecida."
            return {"status": "erro", "acao": acao, "mensagem": f"Não foi possível {acao} o evento: {mensagem}"}

        if acao == "editar":
            evento = (resposta.get("dados") or {}).get("evento")
            if not isinstance(evento, dict):
                return {"status": "erro", "acao": acao,
                        "mensagem": "A edição foi confirmada, mas os dados do evento não foram devolvidos. Confira sua agenda."}
            mensagem_edicao = {
                "todas": f"Todas as ocorrências de '{evento.get('titulo', 'sem título')}' foram atualizadas!",
                "esta_e_seguintes": (f"'{evento.get('titulo', 'sem título')}' foi atualizado a partir "
                                     "desta ocorrência!"),
            }.get(operacao["entrada"].get("escopo"),
                  f"Evento '{evento.get('titulo', 'sem título')}' atualizado com sucesso!")
            return {"status": "sucesso", "acao": acao,
                    "mensagem": mensagem_edicao,
                    "dados": {"evento": evento}}

        evento = operacao["evento"]
        escopo = operacao["entrada"].get("escopo", "ocorrencia")
        mensagem_exclusao = {
            "ocorrencia": f"A ocorrência de '{evento['titulo']}' foi excluída com sucesso.",
            "todas": f"Todas as ocorrências de '{evento['titulo']}' foram excluídas com sucesso.",
            "esta_e_seguintes": (
                f"'{evento['titulo']}' e as ocorrências seguintes foram excluídas com sucesso."
            ),
        }[escopo]
        return {"status": "sucesso", "acao": acao,
                "mensagem": mensagem_exclusao,
                "dados": {"evento_id": evento["id"], "titulo": evento["titulo"], "evento": evento}}

    @staticmethod
    def _repetir_operacao(operacao: dict, aviso: str) -> dict:
        """A edição corrigida não serve: o cartão volta com o motivo."""
        return {"status": "confirmacao", "acao": operacao["acao"],
                "mensagem": f"{aviso} Escolha outro dia ou horário.",
                "formulario": {**_cartao_da_operacao(operacao), "aviso": aviso}}

    def executar(self, pedido: str) -> dict:
        """Responde um pedido em texto livre.

        Em falha ("erro"/"esclarecimento") de um pedido entendido, a resposta
        leva "pedido" (visualizar, criar, editar ou excluir): quem mostra a
        mensagem pode orientar a mandar um novo pedido completo daquele tipo.
        """
        self._pedido_atual = None
        resposta = self._executar(pedido)
        if (resposta.get("status") in ("erro", "esclarecimento") and "pedido" not in resposta
                and self._pedido_atual in ("visualizar", "criar", "editar", "excluir")):
            resposta = {**resposta, "pedido": self._pedido_atual}
        return resposta

    def _executar(self, pedido: str) -> dict:
        """Interpreta cada pedido de forma independente, sem memória de esclarecimentos."""
        if not isinstance(pedido, str) or not pedido.strip():
            return {"status": "erro", "acao": "esclarecer", "mensagem": "Descreva o que deseja fazer."}
        pedido = pedido.strip()

        if self.lote_pendente is not None:
            confirmacao = classificar_confirmacao(pedido)
            if confirmacao is None:
                return {
                    "status": "confirmacao",
                    "acao": self.lote_pendente["acao"],
                    "mensagem": "Responda 'sim' para confirmar ou 'não' para cancelar o lote.",
                }
            return self._confirmar_lote(confirmacao)

        if self.busca_pendente is not None:
            confirmacao = classificar_confirmacao(pedido)
            if confirmacao is None:
                return {"status": "confirmacao", "acao": self.busca_pendente["acao"],
                        "mensagem": "Responda 'sim' para procurar o evento ou 'não' para cancelar."}
            return self.confirmar_busca(confirmacao)

        if self.consulta_pendente is not None:
            confirmacao = classificar_confirmacao(pedido)
            if confirmacao is None:
                return {"status": "confirmacao", "acao": "visualizar",
                        "mensagem": "Responda 'sim' para consultar ou 'não' para cancelar."}
            return self.confirmar_consulta(confirmacao)

        if self.operacao_pendente is not None:
            resposta = _normalizar(pedido)
            if resposta in ("nao", "cancelar"):
                return self._confirmar_operacao_evento(False)
            if resposta == "sim":
                return self._confirmar_operacao_evento(True)
            return {"status": "confirmacao", "acao": self.operacao_pendente["acao"],
                    "mensagem": "Responda 'sim' para confirmar ou 'não' para cancelar a operação."}

        if self.exclusao_recorrente_pendente is not None:
            pendencia = self.exclusao_recorrente_pendente
            acao_pendente = pendencia.get("acao", "excluir")
            escopo = _normalizar_escopo_exclusao(
                _interpretar_escopo_exclusao(pedido) or pedido
            )
            if escopo is None:
                verbo = "editar" if acao_pendente == "editar" else "excluir"
                return {
                    "status": "esclarecimento",
                    "acao": "esclarecer",
                    "mensagem": f"Escolha uma opção para definir quais ocorrências {verbo}.",
                    "quick_replies": list(OPCOES_DE_ESCOPO),
                }
            self.exclusao_recorrente_pendente = None
            if isinstance(pendencia.get("eventos"), list):
                chave = "escopo_edicao" if acao_pendente == "editar" else "escopo_exclusao"
                return self._preparar_operacao_evento(
                    acao_pendente, {"eventos": pendencia["eventos"], chave: escopo},
                )
            # O evento já foi encontrado: segue direto para a confirmação.
            return self._propor_para_evento(
                acao_pendente, pendencia["evento"], pendencia.get("alteracoes"), escopo
            )

        # A única mensagem contextual é 'sim'/'não' para um evento já confirmado na prévia.
        # No chat web a resposta vem dos botões (POST /chat/confirmar); o texto
        # continua valendo para quem usa o Supervisor fora do navegador.
        if self.evento_pendente is not None:
            confirmacao = classificar_confirmacao(pedido)
            if confirmacao is None:
                return {"status": "confirmacao", "acao": "criar",
                        "mensagem": "Responda 'sim' para criar o evento ou 'não' para cancelar."}
            return self.confirmar_evento(confirmacao)

        # Prévia de um cronograma aguardando: "sim"/"não" é lido pela string, sem LLM.
        if self.cronograma_pendente is not None:
            confirmacao = classificar_confirmacao(pedido)
            if confirmacao is None:
                return {"status": "confirmacao", "acao": "planejar",
                        "mensagem": "Responda 'sim' para criar os eventos ou 'não' para cancelar."}
            return self.confirmar_agendamento(confirmacao)

        # Antes da LLM: ela poderia transformar "-1h" em um horário válido.
        if tem_numero_negativo(pedido):
            return {"status": "esclarecimento", "acao": "esclarecer",
                    "mensagem": "Horários, durações e prazos não podem ser negativos. Envie um novo pedido completo."}

        # Pedido de projeto não depende da LLM (e pode citar "agenda" ou "marcar").
        # O Supervisor não planeja: devolve status "indisponivel" com acao
        # "planejar", e quem chamou encaminha o texto ao Planejador
        # (backend/chat.py emite "pedir_projeto"; cli.py chama o fluxo de projeto).
        if pede_projeto(pedido):
            return self._indisponivel("planejar")

        agora_dt = datetime.now(config.FUSO)
        try:
            prompt = PROMPT_SUPERVISOR.format(
                agora=_calendario_para_o_prompt(agora_dt), pedido=pedido
            )
            texto_llm = self.consultar_llm(prompt)
            interpretacao = InterpretacaoSupervisor.model_validate(extrair_json(texto_llm))
        except (ErroLLM, ValueError, ValidationError, TypeError) as erro:
            return {"status": "erro", "acao": "interpretar", "mensagem": f"Não consegui interpretar o pedido: {erro}"}
        self._pedido_atual = interpretacao.acao

        # Consulta de um dia citado no texto não precisa de horário: se a LLM
        # pediu mais dados, consulta o dia inteiro.
        if interpretacao.acao == "esclarecer" and consulta_agenda(pedido):
            dia_inteiro = _consulta_do_dia(pedido, agora_dt)
            if dia_inteiro:
                interpretacao = InterpretacaoSupervisor(acao="visualizar", dados=dia_inteiro)

        if interpretacao.acao == "esclarecer":
            mensagem = (interpretacao.pergunta or "Informações insuficientes.").strip()
            if re.search(r"\bescopo\s+de\s+exclusao\b", _normalizar(mensagem)):
                mensagem = _remover_escopo_da_pergunta_de_exclusao(mensagem)
            # A LLM às vezes já pede o novo pedido: não repetir.
            if "novo pedido" not in _normalizar(mensagem):
                mensagem += " Envie um novo pedido completo."
            return {"status": "esclarecimento", "acao": "esclarecer", "mensagem": mensagem}

        if interpretacao.acao == "visualizar":
            try:
                dados = interpretacao.dados
                campos_validos = {"inicio", "fim", "tipo"}
                if (
                    not isinstance(dados, dict)
                    or not {"inicio", "fim"}.issubset(dados)
                    or set(dados) - campos_validos
                ):
                    raise ValueError("Informe início e fim.")
                tipo = dados.get("tipo", "livres")
                if tipo not in ("livres", "eventos", "conflitos"):
                    raise ValueError("Escolha entre consultar horários livres, eventos marcados ou conflitos.")
                periodo = PedidoVisualizacao.model_validate(
                    {"inicio": dados["inicio"], "fim": dados["fim"]}
                )
                periodo = _ajustar_data_da_consulta(pedido, periodo, agora_dt)
            except (ValidationError, ValueError, TypeError):
                return {"status": "esclarecimento", "acao": "esclarecer", "mensagem": "Não consegui identificar um período válido para consulta."}
            entrada = periodo.model_dump(mode="json", exclude_none=True)
            if self.confirmar_visualizacao:
                self.consulta_pendente = {"tipo": tipo, **entrada}
                return self._pedir_consulta(self.consulta_pendente)
            return self._consultar(tipo, entrada)

        if interpretacao.acao == "criar":
            return self._preparar_criacoes(interpretacao.dados, pedido)

        if interpretacao.acao in ("editar", "excluir"):
            return self._preparar_operacao_evento(
                interpretacao.acao, interpretacao.dados, pedido=pedido
            )

        return self._indisponivel(interpretacao.acao)

    @staticmethod
    def _indisponivel(acao: str) -> dict:
        mensagens = {
            "planejar": ("Isso é um pedido de projeto: quem cuida dele é o Planejador, que divide "
                         "o projeto em etapas e encaixa na sua agenda. Descreva o que o software "
                         "faz, as funcionalidades e, se tiver, o prazo."),
            "fora_escopo": ("Não entendi. Você quer visualizar sua agenda, criar, editar ou "
                            "excluir um evento, ou planejar um projeto? Pode me dizer que eu faço!"),
        }
        return {"status": "indisponivel", "acao": acao,
                "mensagem": mensagens.get(acao, "Essa funcionalidade ainda não está disponível.")}
