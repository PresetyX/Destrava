"""Cartão de confirmação editável no chat: visualizar, criar, editar e excluir.

Antes de agir, o chat mostra o período, o dia e o horário entendidos num cartão
("pedir_formulario"); o clique em Confirmar manda os valores corrigidos em
POST /chat/confirmar {"confirmado": true, "valores": {"inicio", "fim"}}.
Sem Google, Ollama ou rede.
"""

import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.chat import router
from destrava.agents.supervisor import AgenteSupervisor
from destrava.core import config

AMANHA = datetime.now(config.FUSO).date() + timedelta(days=1)
DIA = datetime.combine(AMANHA, datetime.min.time(), tzinfo=config.FUSO)
REUNIAO = {
    "id": "evt-10", "titulo": "Reunião", "tipo": "evento",
    "inicio": DIA.replace(hour=10).isoformat(), "fim": DIA.replace(hour=11).isoformat(),
}


def _local(hora: int, dia=AMANHA) -> str:
    """Como o cartão manda: data e hora sem fuso."""
    return f"{dia.isoformat()}T{hora:02d}:00"


@pytest.fixture
def cenario(monkeypatch):
    consultas: list[dict] = []
    visualizador = MagicMock()

    def visualizar(entrada, incluir_ocupados=False, incluir_conflitos=False):
        consultas.append(entrada)
        if incluir_ocupados:
            return {"status": "sucesso", "dados": {"ocupados": [REUNIAO], "conflitos": []}}
        return {"status": "sucesso", "dados": {
            "livres": [{"inicio": entrada["inicio"], "fim": entrada["fim"], "duracao_minutos": 60}],
            "total_minutos_livres": 60,
        }}

    visualizador.executar_json.side_effect = visualizar
    criador, editor, excluidor = MagicMock(), MagicMock(), MagicMock()
    criador.executar_json.side_effect = lambda e: {"status": "sucesso", "dados": {"evento": {"id": "novo", **e}}}
    editor.executar_json.return_value = {"status": "sucesso", "dados": {"evento": REUNIAO}}
    excluidor.executar_json.return_value = {"status": "sucesso"}
    supervisor = AgenteSupervisor(visualizador=visualizador, criador=criador, editor=editor, excluidor=excluidor)
    supervisor.confirmar_visualizacao = True

    interpretacoes: list[dict] = []
    monkeypatch.setattr(
        "backend.chat.perguntar",
        lambda prompt, formato=None, modelo=None: json.dumps(interpretacoes.pop(0)),
    )
    app = FastAPI()
    app.include_router(router)
    app.state.supervisor = supervisor
    return TestClient(app), interpretacoes, consultas, criador, editor, excluidor


def _linhas(resposta) -> list[dict]:
    assert resposta.status_code == 200
    return [json.loads(linha) for linha in resposta.text.splitlines() if linha.strip()]


def _pedir(cliente, interpretacoes, interpretacao: dict, texto: str = "pedido") -> list[dict]:
    interpretacoes.append(interpretacao)
    return _linhas(cliente.post("/chat/stream", json={"mensagens": [{"papel": "usuario", "conteudo": texto}]}))


def _pedir_operacao(cliente, interpretacoes, interpretacao: dict) -> list[dict]:
    """Editar/excluir: confirma o cartão da busca (evento, dia e hora) e devolve o cartão da operação."""
    busca = _pedir(cliente, interpretacoes, interpretacao)
    assert _cartao(busca)["acao"] == "buscar"
    return _confirmar(cliente)


def _confirmar(cliente, confirmado=True, valores=None) -> list[dict]:
    corpo = {"confirmado": confirmado} | ({"valores": valores} if valores else {})
    return _linhas(cliente.post("/chat/confirmar", json=corpo))


def _cartao(linhas: list[dict]) -> dict | None:
    return next((l["formulario"] for l in linhas if l["tipo"] == "pedir_formulario"), None)


def _texto(linhas: list[dict]) -> str:
    return "".join(l["valor"] for l in linhas if l["tipo"] == "token")


VER_AMANHA = {"acao": "visualizar", "dados": {
    "inicio": DIA.isoformat(), "fim": (DIA + timedelta(days=1)).isoformat(), "tipo": "livres"}}
CRIAR = {"acao": "criar", "dados": {
    "titulo": "Estudo", "inicio": DIA.replace(hour=14).isoformat(), "fim": DIA.replace(hour=15).isoformat()}}
EDITAR = {"acao": "editar", "dados": {
    "titulo_evento": "Reunião", "data_evento": AMANHA.isoformat(), "hora_evento": "10:00",
    "alteracoes": {"local": "Biblioteca"}}}
EDITAR_HORARIO = {"acao": "editar", "dados": {
    "titulo_evento": "Reunião", "data_evento": AMANHA.isoformat(), "hora_evento": "10:00",
    "alteracoes": {"inicio": DIA.replace(hour=14).isoformat(), "fim": DIA.replace(hour=15).isoformat()}}}
EXCLUIR = {"acao": "excluir", "dados": {
    "titulo_evento": "Reunião", "data_evento": AMANHA.isoformat(), "hora_evento": "10:00"}}


def test_visualizar_mostra_o_periodo_e_so_consulta_depois_de_confirmar(cenario):
    cliente, interpretacoes, consultas, *_ = cenario
    previa = _pedir(cliente, interpretacoes, VER_AMANHA)

    cartao = _cartao(previa)
    assert cartao["acao"] == "visualizar" and cartao["tipo"] == "livres"
    assert cartao["inicio"].startswith(AMANHA.isoformat())
    assert "pedir_confirmacao" not in [l["tipo"] for l in previa]
    # O texto diz o que vai verificar e que ainda não verificou: o "dia inteiro"
    # é o período da busca, não um resultado ("o dia todo está livre").
    assert _texto(previa).startswith(
        f"Vou verificar na sua agenda **quais horários estão livres** no dia {AMANHA:%d/%m/%Y}, entre 00:00 e 23:59."
    )
    assert "Ainda não consultei" in _texto(previa)
    assert consultas == []

    resultado = _confirmar(cliente)
    assert len(consultas) == 1 and consultas[0]["inicio"].startswith(AMANHA.isoformat())
    assert "livres" in _texto(resultado)


def test_visualizar_usa_o_periodo_corrigido_no_cartao(cenario):
    cliente, interpretacoes, consultas, *_ = cenario
    _pedir(cliente, interpretacoes, VER_AMANHA)
    depois = AMANHA + timedelta(days=2)

    _confirmar(cliente, valores={"inicio": _local(8, depois), "fim": _local(18, depois)})

    assert consultas[0]["inicio"] == datetime.combine(depois, datetime.min.time(), tzinfo=config.FUSO).replace(hour=8).isoformat()
    assert consultas[0]["fim"].startswith(f"{depois.isoformat()}T18:00")


def test_cancelar_a_consulta_encerra_sem_consultar(cenario):
    cliente, interpretacoes, consultas, *_ = cenario
    _pedir(cliente, interpretacoes, VER_AMANHA)

    linhas = _confirmar(cliente, confirmado=False)

    assert consultas == []
    assert "cancelada" in _texto(linhas)
    assert {"tipo": "fim_conversa"} in linhas


def test_periodo_invertido_volta_o_cartao_com_o_motivo(cenario):
    cliente, interpretacoes, consultas, *_ = cenario
    _pedir(cliente, interpretacoes, VER_AMANHA)

    linhas = _confirmar(cliente, valores={"inicio": _local(18), "fim": _local(8)})

    assert consultas == []
    assert _cartao(linhas)["aviso"] == "O fim deve ser depois do início."
    # A consulta continua esperando: um segundo envio, agora válido, consulta.
    _confirmar(cliente, valores={"inicio": _local(8), "fim": _local(18)})
    assert len(consultas) == 1


def test_criar_com_horario_corrigido_cria_no_novo_horario(cenario):
    cliente, interpretacoes, _, criador, *_ = cenario
    previa = _pedir(cliente, interpretacoes, CRIAR)
    cartao = _cartao(previa)
    assert cartao["acao"] == "criar" and cartao["titulo"] == "Estudo"
    assert cartao["inicio"] == DIA.replace(hour=14).isoformat()

    linhas = _confirmar(cliente, valores={"inicio": _local(16), "fim": _local(17)})

    criado = criador.executar_json.call_args.args[0]
    assert criado["inicio"] == DIA.replace(hour=16).isoformat()
    assert criado["fim"] == DIA.replace(hour=17).isoformat()
    assert any(l["tipo"] == "acao_agenda" and l["acao"] == "created" for l in linhas)


def test_criar_sem_corrigir_usa_o_horario_entendido(cenario):
    cliente, interpretacoes, _, criador, *_ = cenario
    _pedir(cliente, interpretacoes, CRIAR)

    _confirmar(cliente)

    assert criador.executar_json.call_args.args[0]["inicio"] == DIA.replace(hour=14).isoformat()


@pytest.mark.parametrize(
    "valores, motivo",
    [
        ({"inicio": _local(3), "fim": _local(4)}, "sono"),
        ({"inicio": "2020-01-01T10:00", "fim": "2020-01-01T11:00"}, "passado"),
        ({"inicio": _local(15), "fim": _local(14)}, "depois do início"),
    ],
)
def test_criar_com_horario_que_nao_serve_volta_o_cartao(cenario, valores, motivo):
    cliente, interpretacoes, _, criador, *_ = cenario
    _pedir(cliente, interpretacoes, CRIAR)

    linhas = _confirmar(cliente, valores=valores)

    criador.executar_json.assert_not_called()
    cartao = _cartao(linhas)
    assert motivo in cartao["aviso"]
    assert "Confira o motivo no cartão" in _texto(linhas)
    assert {"tipo": "fim_conversa"} not in linhas
    # A criação continua pendente: o cartão pode ser enviado de novo.
    _confirmar(cliente, valores={"inicio": _local(16), "fim": _local(17)})
    criador.executar_json.assert_called_once()


def test_editar_sem_mudar_horario_nao_tem_campos_de_data(cenario):
    """Só local, título ou descrição: o cartão mostra as mudanças, sem calendário."""
    cliente, interpretacoes, *_ = cenario
    previa = _pedir_operacao(cliente, interpretacoes, EDITAR)
    cartao = _cartao(previa)
    assert cartao["acao"] == "editar"
    assert cartao["evento"]["titulo"] == "Reunião"
    assert cartao["alteracoes"] == {"local": "Biblioteca"}
    assert "inicio" not in cartao and "fim" not in cartao
    assert _texto(previa).startswith("Vou editar **Reunião**. Confira as mudanças")


def test_editar_horario_mostra_o_dia_e_o_horario_e_aplica_a_correcao(cenario):
    cliente, interpretacoes, _, _, editor, _ = cenario
    previa = _pedir_operacao(cliente, interpretacoes, EDITAR_HORARIO)
    cartao = _cartao(previa)
    assert (cartao["inicio"], cartao["fim"]) == (DIA.replace(hour=14).isoformat(), DIA.replace(hour=15).isoformat())
    # O próprio evento não conta como sobreposição.
    assert cartao["sobreposicoes"] == []

    _confirmar(cliente, valores={"inicio": _local(16), "fim": _local(17)})

    entrada = editor.executar_json.call_args.args[0]
    assert entrada["inicio"] == DIA.replace(hour=16).isoformat()
    assert entrada["fim"] == DIA.replace(hour=17).isoformat()


def test_criar_sobre_outro_evento_avisa_e_deixa_agendar(cenario):
    cliente, interpretacoes, _, criador, *_ = cenario
    sobre_a_reuniao = {"acao": "criar", "dados": {
        "titulo": "Estudo", "inicio": DIA.replace(hour=10, minute=30).isoformat(),
        "fim": DIA.replace(hour=11, minute=30).isoformat()}}
    previa = _pedir(cliente, interpretacoes, sobre_a_reuniao)

    cartao = _cartao(previa)
    assert cartao["sobreposicoes"] == [{k: REUNIAO[k] for k in ("titulo", "inicio", "fim")}]
    assert "se sobrepõe a outro evento" in _texto(previa)
    criador.executar_json.assert_not_called()

    _confirmar(cliente)  # agendar mesmo assim
    criador.executar_json.assert_called_once()


def test_corrigir_para_cima_de_outro_evento_avisa_antes_de_agendar(cenario):
    cliente, interpretacoes, _, criador, *_ = cenario
    _pedir(cliente, interpretacoes, CRIAR)

    linhas = _confirmar(cliente, valores={"inicio": _local(10), "fim": _local(11)})

    criador.executar_json.assert_not_called()
    cartao = _cartao(linhas)
    assert cartao["inicio"] == DIA.replace(hour=10).isoformat()
    assert [c["titulo"] for c in cartao["sobreposicoes"]] == ["Reunião"]
    # A pessoa viu o aviso: Agendar sem mudar nada cria no horário corrigido.
    _confirmar(cliente)
    assert criador.executar_json.call_args.args[0]["inicio"] == DIA.replace(hour=10).isoformat()


def test_editar_horario_sobre_outro_evento_avisa(cenario):
    cliente, interpretacoes, _, _, editor, _ = cenario
    outro = {**REUNIAO, "id": "evt-20", "titulo": "Aula",
             "inicio": DIA.replace(hour=14).isoformat(), "fim": DIA.replace(hour=16).isoformat()}
    visualizar = cliente.app.state.supervisor.visualizador.executar_json.side_effect
    cliente.app.state.supervisor.visualizador.executar_json.side_effect = (
        lambda entrada, **opcoes: (
            {"status": "sucesso", "dados": {"ocupados": [REUNIAO, outro], "conflitos": []}}
            if opcoes.get("incluir_ocupados") else visualizar(entrada)
        )
    )
    previa = _pedir_operacao(cliente, interpretacoes, EDITAR_HORARIO)

    assert [c["titulo"] for c in _cartao(previa)["sobreposicoes"]] == ["Aula"]
    assert "se sobrepõe" in _texto(previa)
    _confirmar(cliente)
    editor.executar_json.assert_called_once()


def test_editar_sem_corrigir_nao_muda_o_horario(cenario):
    cliente, interpretacoes, _, _, editor, _ = cenario
    _pedir_operacao(cliente, interpretacoes, EDITAR)

    _confirmar(cliente)

    assert editor.executar_json.call_args.args[0] == {"id": "evt-10", "local": "Biblioteca"}


def test_editar_para_o_horario_de_sono_volta_o_cartao(cenario):
    cliente, interpretacoes, _, _, editor, _ = cenario
    _pedir_operacao(cliente, interpretacoes, EDITAR_HORARIO)

    linhas = _confirmar(cliente, valores={"inicio": _local(3), "fim": _local(4)})

    editor.executar_json.assert_not_called()
    assert "sono" in _cartao(linhas)["aviso"]


def test_excluir_mostra_o_evento_sem_campos_de_horario(cenario):
    cliente, interpretacoes, _, _, _, excluidor = cenario
    previa = _pedir_operacao(cliente, interpretacoes, EXCLUIR)
    cartao = _cartao(previa)
    assert cartao["acao"] == "excluir"
    assert cartao["evento"] == {k: REUNIAO[k] for k in ("titulo", "inicio", "fim")}
    assert "inicio" not in cartao

    # Valores enviados por engano não mudam o que é excluído.
    _confirmar(cliente, valores={"inicio": _local(16), "fim": _local(17)})
    excluidor.executar_json.assert_called_once_with({"id": "evt-10"})


@pytest.mark.parametrize("pedido", [CRIAR, EDITAR, EXCLUIR])
def test_cancelar_no_cartao_nao_altera_a_agenda(cenario, pedido):
    cliente, interpretacoes, _, criador, editor, excluidor = cenario
    _pedir(cliente, interpretacoes, pedido)

    linhas = _confirmar(cliente, confirmado=False)

    for agente in (criador, editor, excluidor):
        agente.executar_json.assert_not_called()
    assert {"tipo": "fim_conversa"} in linhas


def test_texto_digitado_com_cartao_aberto_nao_age(cenario):
    cliente, interpretacoes, consultas, *_ = cenario
    _pedir(cliente, interpretacoes, VER_AMANHA)

    linhas = _linhas(cliente.post("/chat/stream", json={"mensagens": [{"papel": "usuario", "conteudo": "sim"}]}))

    assert consultas == []
    assert "pedir_confirmacao" in [l["tipo"] for l in linhas]


@pytest.mark.parametrize("valores", [{"inicio": "2026-12-03T10:00"}, {"inicio": 1, "fim": 2}, "amanhã"])
def test_valores_do_cartao_precisam_de_inicio_e_fim(cenario, valores):
    cliente, *_ = cenario
    assert cliente.post("/chat/confirmar", json={"confirmado": True, "valores": valores}).status_code == 422


def test_supervisor_fora_do_chat_consulta_direto():
    """CLI e outros usos: a consulta não espera cartão."""
    visualizador = MagicMock()
    visualizador.executar_json.return_value = {"status": "sucesso", "dados": {"livres": [], "total_minutos_livres": 0}}
    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        consultar_llm=lambda prompt: json.dumps(VER_AMANHA),
    )
    resposta = supervisor.executar("Quais horários livres amanhã?")
    assert resposta["status"] == "sucesso"
    assert supervisor.consulta_pendente is None


# --- Busca do evento (editar/excluir): "Vou procurar o evento X no dia Y às H" ---

def test_editar_e_excluir_confirmam_o_evento_antes_de_procurar(cenario):
    cliente, interpretacoes, consultas, _, editor, _ = cenario
    busca = _pedir(cliente, interpretacoes, EDITAR)

    cartao = _cartao(busca)
    assert cartao == {"acao": "buscar", "operacao": "editar", "titulo": "Reunião",
                      "data": AMANHA.isoformat(), "hora": "10:00", "aviso": None}
    assert _texto(busca).startswith(
        "Para editar, primeiro preciso encontrar o evento **Reunião** na sua agenda. "
        f"Vou procurar no dia {AMANHA:%d/%m/%Y}, com início às 10:00."
    )
    assert "Ainda não procurei" in _texto(busca)
    editor.executar_json.assert_not_called()

    operacao = _confirmar(cliente)
    assert _cartao(operacao)["acao"] == "editar"


def test_busca_com_dia_e_hora_corrigidos(cenario):
    """O evento estava em outro dia: a pessoa corrige no cartão e a busca acha."""
    cliente, interpretacoes, _, _, _, excluidor = cenario
    errado = {"acao": "excluir", "dados": {**EXCLUIR["dados"], "data_evento": (AMANHA + timedelta(days=1)).isoformat(),
                                          "hora_evento": "15:00"}}
    _pedir(cliente, interpretacoes, errado)

    operacao = _confirmar(cliente, valores={"data": AMANHA.isoformat(), "hora": "10:00"})

    assert _cartao(operacao)["evento"]["titulo"] == "Reunião"
    _confirmar(cliente)
    excluidor.executar_json.assert_called_once_with({"id": "evt-10"})


def test_busca_sem_hora_procura_no_dia_todo(cenario):
    cliente, interpretacoes, *_ = cenario
    _pedir(cliente, interpretacoes, EXCLUIR)

    operacao = _confirmar(cliente, valores={"data": AMANHA.isoformat(), "hora": ""})

    assert _cartao(operacao)["acao"] == "excluir"


def test_busca_que_nao_acha_explica_e_nao_altera(cenario):
    cliente, interpretacoes, _, _, editor, excluidor = cenario
    _pedir(cliente, interpretacoes, EXCLUIR)

    linhas = _confirmar(cliente, valores={"data": AMANHA.isoformat(), "hora": "18:00"})

    assert "Não encontrei 'Reunião'" in _texto(linhas)
    excluidor.executar_json.assert_not_called()


@pytest.mark.parametrize("valores, aviso", [
    ({"data": "03/12/2026"}, "Escolha um dia válido."),
    ({"data": AMANHA.isoformat(), "hora": "25:00"}, "Escolha uma hora válida ou deixe em branco."),
])
def test_busca_com_valor_invalido_volta_o_cartao(cenario, valores, aviso):
    cliente, interpretacoes, *_ = cenario
    _pedir(cliente, interpretacoes, EDITAR)

    linhas = _confirmar(cliente, valores=valores)

    assert _cartao(linhas)["aviso"] == aviso


def test_cancelar_a_busca_encerra(cenario):
    cliente, interpretacoes, *_ = cenario
    _pedir(cliente, interpretacoes, EDITAR)

    linhas = _confirmar(cliente, confirmado=False)

    assert "Busca cancelada" in _texto(linhas)
    assert {"tipo": "fim_conversa"} in linhas


# --- Falhas: a mensagem diz que é preciso mandar um novo pedido completo ---

def test_busca_que_nao_acha_pede_um_novo_pedido_completo(cenario):
    """Ex.: "Não encontrei 'Finalização' nessa data. ... Confira o título e a data." + orientação."""
    cliente, interpretacoes, *_ = cenario
    _pedir(cliente, interpretacoes, EXCLUIR)

    texto = _texto(_confirmar(cliente, valores={"data": AMANHA.isoformat(), "hora": "18:00"}))

    assert texto.startswith("Não encontrei 'Reunião'")
    assert "**Para tentar de novo, envie um novo pedido completo, em uma única mensagem.**" in texto
    assert "Eu não continuo o pedido anterior" in texto
    assert "o nome do evento, o dia e a hora" in texto and "Exclua a reunião de sexta às 10h" in texto


@pytest.mark.parametrize(
    "interpretacao, inclui",
    [
        ({"acao": "criar", "dados": {"titulo": "Estudo"}}, "o título, o dia e os horários de início e fim"),
        ({"acao": "visualizar", "dados": {"inicio": "x"}}, "o que quer ver e o dia ou período"),
        ({"acao": "esclarecer", "pergunta": "Qual evento? Envie um novo pedido completo."}, "Quais horários livres"),
    ],
)
def test_falhas_do_supervisor_pedem_um_novo_pedido_completo(cenario, interpretacao, inclui):
    cliente, interpretacoes, *_ = cenario

    texto = _texto(_pedir(cliente, interpretacoes, interpretacao))

    assert texto.count("novo pedido completo") == 1
    assert "**Para tentar de novo, envie um novo pedido completo, em uma única mensagem.**" in texto
    assert inclui in texto
