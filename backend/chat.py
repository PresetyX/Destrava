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
        {"tipo": "pedir_confirmacao"}                 mostrar os botões Sim e Não
        {"tipo": "quick_replies", "opcoes": [...]}    mostrar opções de esclarecimento

POST /chat/confirmar {"confirmado": bool} é o clique em um desses botões e
responde no mesmo formato NDJSON. No chat web, texto digitado nunca confirma:
com uma pendência aberta, o backend só mostra os botões de novo.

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
from collections.abc import Iterator
from functools import partial
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field, StrictBool

from backend.database import salvar_storypoints_eventos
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


class ConfirmarChatRequest(BaseModel):
    confirmado: StrictBool


class ChatRequest(BaseModel):
    modelo: str = ""
    sistema: str = ""
    mensagens: list[MensagemChat] = Field(min_length=1)


def _supervisor(request: Request) -> AgenteSupervisor:
    """Cria o Supervisor na primeira mensagem (e não ao subir o servidor)."""
    estado = request.app.state
    if getattr(estado, "supervisor", None) is None:
        estado.supervisor = AgenteSupervisor(
            visualizador=getattr(estado, "visualizador", None),
            planejador=getattr(estado, "planejador", None),
        )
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
    """Ação que espera um Sim ou Não, se houver."""
    lote = getattr(supervisor, "lote_pendente", None)
    if isinstance(lote, dict) and lote.get("acao") in ("criar", "editar", "excluir"):
        return lote["acao"]
    if getattr(supervisor, "evento_pendente", None) is not None:
        return "criar"
    operacao = getattr(supervisor, "operacao_pendente", None)
    if isinstance(operacao, dict) and operacao.get("acao") in ("editar", "excluir"):
        return operacao["acao"]
    if getattr(supervisor, "cronograma_pendente", None) is not None:
        return "planejar"
    return None


def respostas_da_confirmacao(supervisor: AgenteSupervisor, confirmado: bool) -> Iterator[str]:
    """Executa o clique em Sim ou Não e devolve as linhas NDJSON da resposta."""
    if confirmado:
        mensagens = {
            "criar": "Criando eventos no Google Agenda…",
            "editar": "Atualizando eventos no Google Agenda…",
            "excluir": "Excluindo eventos do Google Agenda…",
            "planejar": "Criando eventos do cronograma…",
        }
        yield _linha({
            "tipo": "status",
            "valor": mensagens.get(
                _acao_pendente(supervisor), "Atualizando o Google Agenda…"
            ),
        })

    with _lock:
        pendente = _acao_pendente(supervisor)
        try:
            if getattr(supervisor, "lote_pendente", None) is not None:
                resposta = supervisor._confirmar_lote(confirmado)
            elif pendente == "criar":
                resposta = supervisor.confirmar_evento(confirmado)
            elif pendente in ("editar", "excluir"):
                resposta = supervisor._confirmar_operacao_evento(confirmado)
            elif pendente == "planejar":
                resposta = supervisor.confirmar_agendamento(confirmado)
                dados = resposta.get("dados")
                if isinstance(dados, dict):
                    salvar_storypoints_eventos(dados.get("eventos_criados", []))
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
    pede_confirmacao = resposta.get("status") == "confirmacao"
    if pede_confirmacao and mensagem != USE_OS_BOTOES:
        mensagem = _PEDE_PARA_DIGITAR.sub("", mensagem).strip() or USE_OS_BOTOES
    for pedaco in re.findall(r"\S+\s*|\s+", mensagem):
        yield _linha({"tipo": "token", "valor": pedaco})

    for acao, evento in _acoes_agenda(resposta):
        yield _linha({"tipo": "acao_agenda", "acao": acao, "evento": evento})

    if pede_projeto:
        yield _linha({"tipo": "pedir_projeto"})
    # Pedidos não encaminhados pelo Supervisor (exceto fora do escopo): oferecer o painel manual.
    elif resposta.get("status") == "indisponivel" and resposta.get("acao") != "fora_escopo":
        yield _linha({"tipo": "sugerir_painel_manual"})

    if pede_confirmacao:
        yield _linha({"tipo": "pedir_confirmacao"})

    opcoes = resposta.get("quick_replies")
    if isinstance(opcoes, list) and all(isinstance(opcao, str) for opcao in opcoes):
        yield _linha({"tipo": "quick_replies", "opcoes": opcoes})

    # O pedido chegou ao fim: o frontend encerra a conversa e a próxima mensagem
    # começa outra (o Supervisor não tem memória, então não há o que continuar).
    if conversa_terminou(resposta):
        yield _linha({"tipo": "fim_conversa"})


def conversa_terminou(resposta: dict) -> bool:
    """Operação de agenda concluída ou plano agendado/cancelado/impossível."""
    status, acao = resposta.get("status"), resposta.get("acao")
    if resposta.get("encerrar_conversa") is True:
        return True
    if acao in ("criar", "editar", "excluir"):
        return status in ("sucesso", "parcial", "cancelado")
    if acao == "planejar":
        return status in ("sucesso", "parcial", "cancelado") or resposta.get("classificacao") == "impossivel"
    return False


def zerar_supervisor(supervisor: AgenteSupervisor) -> None:
    """Esquece qualquer confirmação pendente (evento avulso ou cronograma)."""
    supervisor.evento_pendente = None
    supervisor.cronograma_pendente = None
    supervisor.operacao_pendente = None
    supervisor.lote_pendente = None
    supervisor.exclusao_recorrente_pendente = None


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
        respostas_da_confirmacao(_supervisor(request), corpo.confirmado),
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
