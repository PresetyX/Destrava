"""Rota POST /chat/stream: o chat do frontend conversando com o Supervisor.

Contrato (frontend/src/services/inference-service.ts):
    Entrada: {"modelo": str, "sistema": str, "mensagens": [{"papel", "conteudo"}]}
    Saída:   NDJSON, um objeto por linha:
        {"tipo": "status", "valor": "..."}            progresso antes da resposta
        {"tipo": "token", "valor": "..."}             pedaço do texto da resposta
        {"tipo": "acao_agenda", "acao": "created" | "updated" | "deleted", "evento": {...}}
        {"tipo": "sugerir_painel_manual"}             a IA não fez o pedido; oferecer o painel
        {"tipo": "pedir_projeto"}                     pedido de plano: a próxima mensagem vai ao Planejador
        {"tipo": "fim_conversa"}                      pedido concluído: a próxima mensagem abre outra conversa
        {"tipo": "pedir_confirmacao", "rotulos"?: {"sim", "nao"}}
                                                      mostrar botões de confirmação (com rótulos opcionais)
        {"tipo": "quick_replies", "opcoes": [...]}    mostrar opções de esclarecimento
        {"tipo": "pedir_formulario", "formulario": {...}}
                                                      cartão de confirmação editável (no lugar de Sim e Não)

O cartão aparece em visualizar, criar, editar e excluir: mostra o período, o dia
e o horário entendidos, editáveis (na exclusão, só o evento), com Confirmar e
Cancelar. "formulario": {"acao", "inicio"?, "fim"?, "tipo"? (visualizar),
"titulo"? (criar), "evento"? e "alteracoes"? (editar/excluir), "aviso"?,
"sobreposicoes"? (criar/editar: eventos que já ocupam parte do horário; não
impedem, a pessoa decide), "resumo_recurrence"? e "recurrence_config"?
(criar/editar recorrente), "lote"? ({"atual", "total"}: posição do cartão numa
edição ou exclusão de vários eventos) e "nao_encontrados"? (no 1º cartão do lote:
eventos do pedido que não foram localizados, com "titulo", "quando" e "motivo")}.
Na edição, "inicio" e "fim" só vêm quando o horário muda.

POST /chat/confirmar {"confirmado": bool, "valores"?: {"inicio", "fim",
"recurrence_config"?} ou {"data", "hora"}} é o clique em um desses botões (Confirmar/Cancelar ou Sim/Não)
e responde no mesmo formato NDJSON. "valores" leva o período corrigido no cartão
("2026-12-03T14:00", no fuso do projeto) ou, na busca, o dia e a hora opcional.
No chat web, texto digitado nunca confirma: com uma pendência aberta, o backend
só mostra os botões de novo.

POST /chat/reiniciar zera as confirmações pendentes do Supervisor (nova conversa).

O Supervisor interpreta só a última mensagem do usuário (ele não usa histórico)
e guarda um único estado de confirmação ("sim"/"não"). Por isso existe uma
instância por processo do backend, protegida por um lock: serve para uso local,
uma pessoa por backend. O "modelo" do seletor do frontend é traduzido para uma
tag do Ollama por config.MODELOS_CHAT; um id desconhecido usa config.MODELO.
"""

import json
import re
import threading
from datetime import date, datetime, timedelta
from collections.abc import Iterator
from functools import partial
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field, StrictBool, model_validator

from backend.database import remover_eventos, salvar_storypoints_eventos
from destrava.agents.planejador import MENSAGEM_NAO_ENTENDI
from destrava.agents.supervisor import AgenteSupervisor
from destrava.core import config
from destrava.core.llm_client import perguntar

router = APIRouter()

_lock = threading.Lock()

USE_OS_BOTOES = "Use os botões **Sim** ou **Não** para responder."
# Frases do Supervisor que pedem para digitar; no chat web quem responde são os botões.
_PEDE_PARA_DIGITAR = re.compile(r"\s*(?:\be )?\bresponda 'sim'[^.]*\.?", re.IGNORECASE)


class MensagemChat(BaseModel):
    papel: Literal["usuario", "assistente"]
    conteudo: str


class ValoresRecorrenciaCartao(BaseModel):
    frequency: Literal["DAILY", "WEEKLY", "MONTHLY"]
    interval: int = Field(default=1, ge=1)
    weekdays: list[Literal["MO", "TU", "WE", "TH", "FR", "SA", "SU"]] = Field(
        default_factory=list
    )
    until: date | None = None


class ValoresCartao(BaseModel):
    """Período e recorrência escolhidos no cartão de confirmação.

    Consulta, criação e edição mandam "inicio" e "fim"; a busca do evento a
    editar/excluir manda "data" e "hora" (vazia = o dia todo). Cartões de
    recorrência também enviam frequency, weekdays, interval e until.
    """

    inicio: str | None = None
    fim: str | None = None
    data: str | None = None
    hora: str | None = None
    recurrence_config: ValoresRecorrenciaCartao | None = None

    @model_validator(mode="after")
    def _periodo_ou_dia(self):
        if (self.inicio is None) != (self.fim is None) or (self.inicio is None and self.data is None):
            raise ValueError("Envie inicio e fim, ou data (e hora).")
        return self

class ConfirmarChatRequest(BaseModel):
    confirmado: StrictBool
    valores: ValoresCartao | None = None


class ChatRequest(BaseModel):
    modelo: str = ""
    sistema: str = ""
    mensagens: list[MensagemChat] = Field(min_length=1)


def _supervisor(request: Request) -> AgenteSupervisor:
    """O Supervisor do chat: o criado ao subir o servidor (main.py) ou, sem ele, um novo."""
    estado = request.app.state
    if getattr(estado, "supervisor", None) is None:
        estado.supervisor = AgenteSupervisor(
            visualizador=getattr(estado, "visualizador", None),
            planejador=getattr(estado, "planejador", None),
        )
    # No chat, a consulta e a busca do evento a editar/excluir passam pelo cartão
    # de confirmação. Ligado aqui (e não só ao criar), porque o main.py cria o
    # Supervisor ao subir o servidor.
    estado.supervisor.confirmar_visualizacao = True
    return estado.supervisor


def _linha(objeto: dict) -> str:
    return json.dumps(objeto, ensure_ascii=False) + "\n"


def _acoes_agenda(resposta: dict) -> list[tuple[str, dict]]:
    if resposta.get("status") not in ("sucesso", "parcial"):
        return []
    dados = resposta.get("dados")
    acao = resposta.get("acao")
    eventos = dados.get("eventos") if isinstance(dados, dict) else None
    acao_frontend = {
        "criar": "created",
        "editar": "updated",
        "excluir": "deleted",
    }.get(acao)
    if acao_frontend and isinstance(eventos, list):
        return [
            (acao_frontend, evento)
            for evento in eventos
            if isinstance(evento, dict) and evento.get("id")
        ]
    if acao == "criar" and isinstance(dados, dict) and dados.get("id"):
        return [("created", dados)]
    if acao == "editar" and isinstance(dados, dict) and isinstance(dados.get("evento"), dict):
        return [("updated", dados["evento"])]
    if acao == "excluir" and isinstance(dados, dict) and isinstance(dados.get("evento"), dict):
        return [("deleted", dados["evento"])]
    if isinstance(dados, dict) and isinstance(dados.get("eventos_criados"), list):
        return [("created", evento) for evento in dados["eventos_criados"] if isinstance(evento, dict)]
    return []


def _esquecer_excluidos(acoes: list[tuple[str, dict]]) -> None:
    """Eventos excluídos pelo chat saem do banco local (progresso do projeto).

    Uma falha aqui não muda o que já foi feito na agenda.
    """
    ids = [evento.get("id") for acao, evento in acoes if acao == "deleted"]
    if not ids:
        return
    try:
        remover_eventos(ids)
    except Exception as erro:
        print(f"Não consegui tirar os eventos excluídos do banco local: {erro}")


def modelo_ollama(modelo_frontend: str) -> str:
    """Tag do Ollama para o id do seletor do frontend."""
    return config.MODELOS_CHAT.get(modelo_frontend, config.MODELO)


def respostas_do_supervisor(
    supervisor: AgenteSupervisor, pedido: str, modelo: str | None = None
) -> Iterator[str]:
    """Executa o pedido e devolve as linhas NDJSON da resposta."""
    yield _linha({"tipo": "status", "valor": f"Consultando o modelo {modelo or config.MODELO}…"})

    with _lock:
        pendente = _acao_pendente(supervisor)
        if pendente:
            # Há uma pergunta aberta: nada digitado cria ou cancela eventos.
            resposta = {"status": "confirmacao", "acao": pendente, "mensagem": USE_OS_BOTOES}
        else:
            if modelo:
                supervisor.consultar_llm = partial(perguntar, modelo=modelo)
            try:
                resposta = supervisor.executar(pedido)
            except Exception as erro:  # o Supervisor não deveria lançar, mas não derrube o stream
                resposta = {"status": "erro", "acao": "interpretar", "mensagem": f"Falha no Supervisor: {erro}"}

    yield from _linhas_da_resposta(resposta)


def _acao_pendente(supervisor: AgenteSupervisor) -> str | None:
    """Ação que espera confirmação, busca ou consulta, se houver."""
    lote = getattr(supervisor, "lote_pendente", None)
    if isinstance(lote, dict) and lote.get("acao") in ("criar", "editar", "excluir"):
        return lote["acao"]
    if getattr(supervisor, "busca_pendente", None) is not None:
        return "buscar"
    if getattr(supervisor, "consulta_pendente", None) is not None:
        return "visualizar"
    if getattr(supervisor, "evento_pendente", None) is not None:
        return "criar"
    operacao = getattr(supervisor, "operacao_pendente", None)
    if isinstance(operacao, dict) and operacao.get("acao") in ("editar", "excluir"):
        return operacao["acao"]
    if getattr(supervisor, "cronograma_pendente", None) is not None:
        return "planejar"
    return None


_STATUS_CONFIRMADO = {
    "criar": "Criando eventos no Google Agenda…",
    "planejar": "Criando eventos do cronograma…",
    "buscar": "Procurando o evento…",
    "visualizar": "Consultando sua agenda…",
    "editar": "Editando no Google Agenda…",
    "excluir": "Excluindo do Google Agenda…",
}


def respostas_da_confirmacao(
    supervisor: AgenteSupervisor, confirmado: bool, valores: dict | None = None
) -> Iterator[str]:
    """Executa o clique em Confirmar/Sim ou Cancelar/Não e devolve as linhas NDJSON da resposta."""
    if confirmado:
        acao = _acao_pendente(supervisor)
        yield _linha({"tipo": "status", "valor": _STATUS_CONFIRMADO.get(acao, "Criando no Google Agenda…")})

    with _lock:
        pendente = _acao_pendente(supervisor)
        try:
            if getattr(supervisor, "lote_pendente", None) is not None:
                resposta = supervisor._confirmar_lote(confirmado, valores)
            elif pendente == "buscar":
                resposta = supervisor.confirmar_busca(confirmado, valores)
            elif pendente == "visualizar":
                resposta = supervisor.confirmar_consulta(confirmado, valores)
            elif pendente == "criar":
                resposta = supervisor.confirmar_evento(confirmado, valores)
            elif pendente in ("editar", "excluir"):
                resposta = supervisor._confirmar_operacao_evento(confirmado, valores)
            elif pendente == "planejar":
                resposta = supervisor.confirmar_agendamento(confirmado)
                dados = resposta.get("dados")
                if isinstance(dados, dict):
                    # O mesmo projeto que o Supervisor gravou em cada evento do Google.
                    salvar_storypoints_eventos(
                        dados.get("eventos_criados", []), projeto_id=dados.get("projeto_id")
                    )
            else:
                resposta = {"status": "erro", "acao": "confirmar",
                            "mensagem": "Não há nada aguardando confirmação. Envie um novo pedido."}
        except Exception as erro:
            resposta = {"status": "erro", "acao": "confirmar", "mensagem": f"Falha ao confirmar: {erro}"}

    yield from _linhas_da_resposta(resposta)


def _linhas_da_resposta(resposta: dict) -> Iterator[str]:
    """Converte a resposta do Supervisor nas linhas NDJSON do chat."""
    # Pedido de plano que o Supervisor não encaminha: responde como o Planejador,
    # pedindo o projeto, e o frontend manda a próxima mensagem para ele
    # ("pedir_projeto"). Fora do escopo ("Me chamo Leonardo") fica no Supervisor,
    # que responde com as opções (criar evento, ver agenda, planejar projeto).
    pede_projeto = resposta.get("status") == "indisponivel" and resposta.get("acao") == "planejar"
    if pede_projeto:
        resposta = {**resposta, "mensagem": MENSAGEM_NAO_ENTENDI}

    mensagem = str(resposta.get("mensagem") or "Não consegui responder agora.")
    # Com botões de resposta rápida (escopo de evento recorrente), o pedido
    # continua pelo botão: não faz sentido mandar um novo pedido completo.
    if resposta.get("status") in ("erro", "esclarecimento") and not resposta.get("quick_replies"):
        mensagem = com_pedido_novo(mensagem, resposta.get("pedido") or resposta.get("acao"))
    pede_confirmacao = resposta.get("status") == "confirmacao"
    formulario = resposta.get("formulario") if pede_confirmacao else None
    if not isinstance(formulario, dict):
        formulario = None
    if formulario is not None:
        mensagem = texto_do_cartao(formulario)
    elif pede_confirmacao and mensagem != USE_OS_BOTOES:
        mensagem = _PEDE_PARA_DIGITAR.sub("", mensagem).strip() or USE_OS_BOTOES
    for pedaco in re.findall(r"\S+\s*|\s+", mensagem):
        yield _linha({"tipo": "token", "valor": pedaco})

    acoes = _acoes_agenda(resposta)
    _esquecer_excluidos(acoes)
    for acao, evento in acoes:
        yield _linha({"tipo": "acao_agenda", "acao": acao, "evento": evento})

    if pede_projeto:
        yield _linha({"tipo": "pedir_projeto"})
    # Pedidos não encaminhados pelo Supervisor (exceto fora do escopo): oferecer o painel manual.
    elif resposta.get("status") == "indisponivel" and resposta.get("acao") != "fora_escopo":
        yield _linha({"tipo": "sugerir_painel_manual"})

    if formulario is not None:
        yield _linha({"tipo": "pedir_formulario", "formulario": formulario})
    elif pede_confirmacao:
        linha = {"tipo": "pedir_confirmacao"}
        if resposta.get("permissao_dia_inteiro") is True:
            # Evento num dia ocupado o dia inteiro: os botões dizem o que vai acontecer.
            linha["rotulos"] = {"sim": "Agendar mesmo assim", "nao": "Cancelar"}
        yield _linha(linha)

    opcoes = resposta.get("quick_replies")
    if isinstance(opcoes, list) and all(isinstance(opcao, str) for opcao in opcoes):
        yield _linha({"tipo": "quick_replies", "opcoes": opcoes})

    # O pedido chegou ao fim: o frontend encerra a conversa e a próxima mensagem
    # começa outra (o Supervisor não tem memória, então não há o que continuar).
    if conversa_terminou(resposta):
        yield _linha({"tipo": "fim_conversa"})


# O que a consulta vai verificar (ainda não verificou): o texto não pode soar como resultado.
_CONSULTAS = {"livres": "quais horários estão livres", "eventos": "quais compromissos estão marcados",
              "conflitos": "se há eventos em conflito"}


def _data_br(data: str | None) -> str:
    """"2026-12-03" -> "03/12/2026"."""
    return "/".join(reversed(str(data or "")[:10].split("-")))


def _periodo_por_extenso(inicio: str | None, fim: str | None) -> str:
    """"no dia 03/12/2026, entre 08:00 e 12:00" (fim à meia-noite = 23:59 do dia anterior)."""
    try:
        a, b = datetime.fromisoformat(str(inicio)), datetime.fromisoformat(str(fim))
    except ValueError:
        return ""
    if b.time() == datetime.min.time() and b.date() > a.date():
        b -= timedelta(minutes=1)
    if a.date() == b.date():
        return f"no dia {a:%d/%m/%Y}, entre {a:%H:%M} e {b:%H:%M}"
    return f"entre {a:%d/%m/%Y} às {a:%H:%M} e {b:%d/%m/%Y} às {b:%H:%M}"


def texto_do_cartao(formulario: dict) -> str:
    """Texto acima do cartão de confirmação (o cartão mostra os dados)."""
    acao = formulario.get("acao")
    if acao == "visualizar":
        # Diz o que vai verificar e que ainda não verificou: "o dia inteiro" é o
        # período da busca, não o resultado.
        texto = (f"Vou verificar na sua agenda **{_CONSULTAS.get(formulario.get('tipo'), 'o que está marcado')}** "
                 f"{_periodo_por_extenso(formulario.get('inicio'), formulario.get('fim'))}.\n\n"
                 "Ainda não consultei. Confira o período no cartão abaixo e clique em **Consultar** "
                 "para ver o resultado.")
    elif acao == "buscar":
        hora = formulario.get("hora")
        operacao = "editar" if formulario.get("operacao") == "editar" else "excluir"
        texto = (f"Para {operacao}, primeiro preciso encontrar o evento **{formulario.get('titulo')}** "
                 f"na sua agenda. Vou procurar no dia {_data_br(formulario.get('data'))}"
                 + (f", com início às {hora}" if hora else ", em qualquer horário") + ".\n\n"
                 "Ainda não procurei. Confira o dia e a hora no cartão abaixo e clique em **Procurar**; "
                 f"depois eu mostro o evento encontrado para você confirmar antes de {operacao}.")
    elif acao == "criar":
        recorrencia = formulario.get("resumo_recurrence")
        repeticao = f" com recorrência: {recorrencia}" if recorrencia else ""
        texto = (
            f"Vou criar **{formulario.get('titulo')}**{repeticao}. "
            "Confira o dia e o horário abaixo e confirme."
        )
    elif acao == "editar":
        titulo = (formulario.get("evento") or {}).get("titulo")
        escopo = {
            "ocorrencia": "somente esta ocorrência de ",
            "todas": "todas as ocorrências da série de ",
            "esta_e_seguintes": "esta ocorrência e as seguintes de ",
        }.get(formulario.get("escopo_edicao"), "")
        if formulario.get("inicio"):
            texto = f"Vou editar {escopo}**{titulo}**. Confira o novo dia e horário abaixo e confirme."
        else:
            texto = f"Vou editar {escopo}**{titulo}**. Confira as mudanças abaixo e confirme."
    else:
        titulo = (formulario.get("evento") or {}).get("titulo")
        escopos = {
            "ocorrencia": "somente esta ocorrência de",
            "todas": "todas as ocorrências da série de",
            "esta_e_seguintes": "esta ocorrência e as seguintes de",
        }
        escopo = escopos.get(formulario.get("escopo_exclusao"), "")
        texto = (
            f"Vou excluir {escopo} **{titulo}**."
            if escopo
            else f"Vou excluir **{titulo}**."
        )
        texto += " Confira o evento abaixo e confirme."
    lote = formulario.get("lote")
    if isinstance(lote, dict) and lote.get("total"):
        texto = f"**Evento {lote.get('atual')} de {lote.get('total')}.** {texto}"
    nao_encontrados = formulario.get("nao_encontrados")
    if isinstance(nao_encontrados, list) and nao_encontrados:
        itens = "\n".join(
            f"- {item.get('titulo')} ({item.get('quando')}): {item.get('motivo')}"
            if item.get("quando") else f"- {item.get('titulo')}: {item.get('motivo')}"
            for item in nao_encontrados if isinstance(item, dict)
        )
        texto = (f"Não consegui encontrar:\n{itens}\n\n"
                 f"Sigo com os que encontrei, um de cada vez.\n\n{texto}")
    # O que foi corrigido no cartão não serviu: o cartão volta, com o motivo em destaque nele.
    if formulario.get("aviso"):
        return "Esse dia ou horário não deu certo. Confira o motivo no cartão abaixo e ajuste."
    if formulario.get("sobreposicoes"):
        verbo = "agendar" if acao == "criar" else "salvar"
        fixos = [s for s in formulario["sobreposicoes"] if s.get("fixo")]
        if len(fixos) == len(formulario["sobreposicoes"]):
            # Só horário fixo: não está no Google Agenda, então a pessoa não o vê lá.
            onde = "um horário fixo seu (que não está no Google Agenda)"
        elif fixos:
            onde = "outros compromissos: um evento da sua agenda e um horário fixo seu (que não está no Google Agenda)"
        else:
            onde = "outro evento da sua agenda"
        return (f"{texto}\n\n**Atenção:** esse horário se sobrepõe a {onde}. "
                f"Veja no cartão e decida se quer {verbo} mesmo assim.")
    return texto


# Depois de uma falha, o Supervisor não continua o pedido anterior (não tem
# memória): a pessoa precisa mandar o pedido inteiro de novo. O que incluir e um
# exemplo, por tipo de pedido.
_PEDIDO_NOVO = {
    "visualizar": ("o que quer ver e o dia ou período", "Quais horários livres eu tenho amanhã à tarde?"),
    "criar": ("o título, o dia e os horários de início e fim", "Marque estudar cálculo amanhã das 14h às 16h"),
    "editar": ("o nome do evento, o dia, a hora e o que vai mudar",
               "Mude a reunião de sexta às 10h para das 16h às 17h"),
    "excluir": ("o nome do evento, o dia e a hora", "Exclua a reunião de sexta às 10h"),
}
# Frase que o Supervisor (ou a LLM) já põe em algumas mensagens ("Envie um novo
# pedido completo."): sai, porque o bloco de orientação substitui.
_PEDE_PEDIDO_NOVO = re.compile(r"\s*[^.?!\n]*\bnovo pedido\b[^.?!\n]*[.?!]?", re.IGNORECASE)


def com_pedido_novo(mensagem: str, pedido: str | None) -> str:
    """Mensagem de falha + a orientação explícita de mandar um novo pedido completo."""
    mensagem = _PEDE_PEDIDO_NOVO.sub("", mensagem).strip()
    if pedido in _PEDIDO_NOVO:
        incluir, exemplo = _PEDIDO_NOVO[pedido]
        orientacao = (f"Inclua tudo de novo: {incluir}. Por exemplo: _\"{exemplo}\"_")
    else:
        orientacao = ("Inclua tudo de novo, por exemplo: _\"Quais horários livres eu tenho amanhã?\"_, "
                      "_\"Marque estudar cálculo amanhã das 14h às 16h\"_ ou "
                      "_\"Exclua a reunião de sexta às 10h\"_.")
    return (f"{mensagem}\n\n**Para tentar de novo, envie um novo pedido completo, em uma única mensagem.** "
            f"Eu não continuo o pedido anterior. {orientacao}")


def conversa_terminou(resposta: dict) -> bool:
    """Operação de agenda concluída ou plano agendado/cancelado/impossível."""
    status, acao = resposta.get("status"), resposta.get("acao")
    if resposta.get("encerrar_conversa") is True:
        return True
    opcoes = resposta.get("quick_replies")
    tem_respostas_rapidas = (
        isinstance(opcoes, list)
        and bool(opcoes)
        and all(isinstance(opcao, str) for opcao in opcoes)
    )
    # Esclarecimentos com botões continuam a operação pendente; erros e outros
    # esclarecimentos pedem um novo pedido completo e encerram a conversa.
    if status in ("erro", "esclarecimento"):
        return not tem_respostas_rapidas
    if acao in ("criar", "editar", "excluir"):
        return status in ("sucesso", "parcial", "cancelado")
    if acao == "visualizar":
        return status == "cancelado"
    if acao == "planejar":
        return status in ("sucesso", "parcial", "cancelado") or resposta.get("classificacao") == "impossivel"
    return False


def zerar_supervisor(supervisor: AgenteSupervisor) -> None:
    """Esquece qualquer confirmação pendente (evento avulso ou cronograma)."""
    supervisor.evento_pendente = None
    supervisor.sobreposicoes_mostradas = []
    supervisor.cronograma_pendente = None
    supervisor.operacao_pendente = None
    supervisor.lote_pendente = None
    supervisor.exclusao_recorrente_pendente = None
    supervisor.consulta_pendente = None
    supervisor.busca_pendente = None
    supervisor.autorizacao_dia_inteiro_pendente = None
    supervisor.dias_inteiros_autorizados = []
    supervisor.dias_inteiros_do_evento = []
    supervisor.resumo_recurrence_pendente = None


@router.post("/chat/reiniciar", status_code=204)
def reiniciar_chat(request: Request) -> Response:
    """Nova conversa: o Supervisor esquece o que estava esperando "sim" ou "não"."""
    supervisor = getattr(request.app.state, "supervisor", None)
    if supervisor is not None:
        with _lock:
            zerar_supervisor(supervisor)
    return Response(status_code=204)


@router.post("/chat/confirmar")
def chat_confirmar(corpo: ConfirmarChatRequest, request: Request) -> StreamingResponse:
    return StreamingResponse(
        respostas_da_confirmacao(
            _supervisor(request), corpo.confirmado,
            corpo.valores.model_dump(mode="json", exclude_none=True) if corpo.valores else None
        ),
        media_type="application/x-ndjson",
    )


@router.post("/chat/stream")
def chat_stream(corpo: ChatRequest, request: Request) -> StreamingResponse:
    pedido = next(
        (m.conteudo for m in reversed(corpo.mensagens) if m.papel == "usuario"),
        "",
    )
    supervisor = _supervisor(request)
    return StreamingResponse(
        respostas_do_supervisor(supervisor, pedido, modelo_ollama(corpo.modelo)),
        media_type="application/x-ndjson",
    )
