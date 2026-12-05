"""Permissão para usar dias marcados como ocupados o dia inteiro.

Criar e editar pelo chat pedem permissão antes de colocar um evento nesses dias.
No planejamento, o usuário escolhe quais dias liberar; se a escolha muda a
classificação do prazo, a prévia avisa e pede para ele revisar.
"""

import json
from datetime import date, datetime, time, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.main as main
from destrava.agents.supervisor import AgenteSupervisor, _dias_inteiros_por_dia
from destrava.core import config
from destrava.core.agenda_engine import montar_visualizacao
from destrava.tools.visualizar import AgenteVisualizar


class VisualizadorFalso(AgenteVisualizar):
    """O Visualizar de verdade, com os eventos da lista no lugar do Google."""

    def __init__(self, eventos: list[dict]):
        self.eventos = eventos

    def executar(self, inicio, fim, duracao_minima=None):
        return montar_visualizacao(
            self.eventos, inicio, fim, duracao_minima=duracao_minima
        ).model_dump(mode="json")


class CriadorFalso:
    def __init__(self):
        self.criados = []

    def executar_json(self, evento):
        criado = {"id": f"e{len(self.criados) + 1}", **evento}
        self.criados.append(criado)
        return {"status": "sucesso", "dados": {"evento": criado}}


class EditorFalso:
    def __init__(self):
        self.pedidos = []

    def executar_json(self, entrada):
        self.pedidos.append(entrada)
        return {"status": "sucesso", "dados": {"evento": {"id": entrada["id"], "titulo": "Reunião"}}}


@pytest.fixture(autouse=True)
def acordado_das_6_as_22(monkeypatch):
    monkeypatch.setattr(config, "HORARIO_ACORDAR", time(6, 0))
    monkeypatch.setattr(config, "HORARIO_DORMIR", time(22, 0))


def _dia(n: int) -> date:
    return datetime.now(config.FUSO).date() + timedelta(days=n)


def _momento(dia: date, hora: int) -> datetime:
    return datetime.combine(dia, time(hora), tzinfo=config.FUSO)


def _dia_inteiro(id_, titulo, primeiro: date, dias: int = 1, transparencia="opaque"):
    return {
        "id": id_, "titulo": titulo, "tipo": "dia_inteiro", "transparencia": transparencia,
        "inicio": _momento(primeiro, 0).isoformat(),
        "fim": _momento(primeiro + timedelta(days=dias), 0).isoformat(),
    }


def _llm(acao, dados):
    return lambda prompt: json.dumps({"acao": acao, "dados": dados, "pergunta": None})


def _pedido_criacao(dia: date):
    return {
        "titulo": "Estudar",
        "inicio": _momento(dia, 10).isoformat(),
        "fim": _momento(dia, 11).isoformat(),
    }


# --- dias quebrados por data ---------------------------------------------------

def test_evento_de_varios_dias_vira_um_pedaco_por_dia():
    viagem = _dia_inteiro("v1", "Viagem", date(2026, 12, 14), dias=3)
    pedacos = _dias_inteiros_por_dia([viagem])
    assert [p["data"] for p in pedacos] == ["2026-12-14", "2026-12-15", "2026-12-16"]
    assert all(p["id"] == "v1" and p["titulo"] == "Viagem" for p in pedacos)


# --- criar pelo chat -----------------------------------------------------------

def test_criar_em_dia_inteiro_ocupado_pede_permissao_e_cria_depois_do_sim():
    amanha = _dia(1)
    criador = CriadorFalso()
    supervisor = AgenteSupervisor(
        visualizador=VisualizadorFalso([_dia_inteiro("f1", "Feriado", amanha)]),
        criador=criador,
        consultar_llm=_llm("criar", _pedido_criacao(amanha)),
    )

    resposta = supervisor.executar("Marque estudar amanhã das 10h às 11h")

    assert resposta["status"] == "confirmacao"
    assert resposta["permissao_dia_inteiro"] is True
    assert resposta["dias_ocupados"][0]["eventos"] == ["Feriado"]
    assert "ocupado o dia inteiro" in resposta["mensagem"]
    assert "mesmo assim" in resposta["mensagem"]
    assert criador.criados == []

    criado = supervisor.confirmar_evento(True)
    assert criado["status"] == "sucesso", criado
    assert len(criador.criados) == 1
    assert supervisor.dias_inteiros_do_evento == []


def test_criar_em_dia_inteiro_ocupado_e_recusar_nao_cria():
    amanha = _dia(1)
    criador = CriadorFalso()
    supervisor = AgenteSupervisor(
        visualizador=VisualizadorFalso([_dia_inteiro("f1", "Feriado", amanha)]),
        criador=criador,
        consultar_llm=_llm("criar", _pedido_criacao(amanha)),
    )
    supervisor.executar("Marque estudar amanhã das 10h às 11h")

    assert supervisor.confirmar_evento(False)["status"] == "cancelado"
    assert criador.criados == []


def test_dia_inteiro_marcado_como_disponivel_nao_pede_permissao():
    amanha = _dia(1)
    supervisor = AgenteSupervisor(
        visualizador=VisualizadorFalso([_dia_inteiro("a1", "Aniversário", amanha, transparencia="transparent")]),
        criador=CriadorFalso(),
        consultar_llm=_llm("criar", _pedido_criacao(amanha)),
    )
    resposta = supervisor.executar("Marque estudar amanhã das 10h às 11h")
    assert resposta["status"] == "confirmacao"
    assert "permissao_dia_inteiro" not in resposta


def test_dia_inteiro_com_outro_evento_no_horario_continua_recusado():
    amanha = _dia(1)
    reuniao = {
        "id": "r1", "titulo": "Reunião", "tipo": "evento",
        "inicio": _momento(amanha, 10).isoformat(), "fim": _momento(amanha, 11).isoformat(),
    }
    supervisor = AgenteSupervisor(
        visualizador=VisualizadorFalso([_dia_inteiro("f1", "Feriado", amanha), reuniao]),
        criador=CriadorFalso(),
        consultar_llm=_llm("criar", _pedido_criacao(amanha)),
    )
    resposta = supervisor.executar("Marque estudar amanhã das 10h às 11h")
    assert resposta["status"] == "erro"
    assert supervisor.evento_pendente is None


# --- editar pelo chat ----------------------------------------------------------

def _reuniao(dia: date):
    return {
        "id": "r1", "titulo": "Reunião", "tipo": "evento",
        "inicio": _momento(dia, 10).isoformat(), "fim": _momento(dia, 11).isoformat(),
    }


def test_editar_para_dia_inteiro_ocupado_pede_permissao():
    amanha, depois = _dia(1), _dia(2)
    editor = EditorFalso()
    dados = {
        "titulo_evento": "Reunião",
        "data_evento": amanha.isoformat(),
        "alteracoes": {
            "inicio": _momento(depois, 14).isoformat(),
            "fim": _momento(depois, 15).isoformat(),
        },
    }
    supervisor = AgenteSupervisor(
        visualizador=VisualizadorFalso([_reuniao(amanha), _dia_inteiro("v1", "Viagem", depois)]),
        editor=editor,
        consultar_llm=_llm("editar", dados),
    )

    resposta = supervisor.executar("Mude a reunião de amanhã para depois de amanhã às 14h")

    assert resposta["status"] == "confirmacao"
    assert resposta["permissao_dia_inteiro"] is True
    assert "Viagem" in resposta["mensagem"] and "mesmo assim" in resposta["mensagem"]
    assert editor.pedidos == []

    assert supervisor._confirmar_operacao_evento(True)["status"] == "sucesso"
    assert len(editor.pedidos) == 1


def test_editar_so_o_titulo_nao_pede_permissao():
    amanha = _dia(1)
    dados = {
        "titulo_evento": "Reunião",
        "data_evento": amanha.isoformat(),
        "alteracoes": {"titulo": "Reunião de equipe"},
    }
    supervisor = AgenteSupervisor(
        visualizador=VisualizadorFalso([_reuniao(amanha), _dia_inteiro("f1", "Feriado", amanha)]),
        editor=EditorFalso(),
        consultar_llm=_llm("editar", dados),
    )
    resposta = supervisor.executar("Renomeie a reunião de amanhã")
    assert resposta["status"] == "confirmacao"
    assert "permissao_dia_inteiro" not in resposta


# --- planejamento --------------------------------------------------------------

TAREFAS = [{"etapa": 1, "titulo": "Protótipo", "story_points": 1}]


def _supervisor_viagem():
    """Viagem de hoje até o prazo: respeitando os dias, não sobra horário nenhum."""
    hoje = _dia(0)
    criador = CriadorFalso()
    supervisor = AgenteSupervisor(
        visualizador=VisualizadorFalso([_dia_inteiro("v1", "Viagem", hoje, dias=4)]),
        criador=criador,
    )
    return supervisor, criador, _dia(3).isoformat()


def test_planejamento_pergunta_os_dias_com_as_duas_classificacoes():
    supervisor, _, prazo = _supervisor_viagem()
    previa = supervisor.preparar_agendamento(prazo, TAREFAS)

    assert previa["status"] == "autorizacao_dia_inteiro", previa
    dados = previa["dados"]
    assert [dia["data"] for dia in dados["dias"]] == [_dia(n).isoformat() for n in range(4)]
    assert all(dia["eventos"] == ["Viagem"] for dia in dados["dias"])
    assert dados["classificacao_original"] == "impossivel"
    assert dados["classificacao_alternativa"] == "tranquilo"
    assert supervisor.cronograma_pendente is None


def test_liberar_um_dia_recalcula_avisa_que_o_prazo_mudou_e_so_usa_esse_dia():
    supervisor, criador, prazo = _supervisor_viagem()
    supervisor.preparar_agendamento(prazo, TAREFAS)
    escolhido = _dia(2).isoformat()

    previa = supervisor.confirmar_autorizacao_dia_inteiro(True, [escolhido])

    assert previa["status"] == "confirmacao", previa
    assert previa["classificacao"] == "tranquilo"
    assert previa["prazo_alterado"] is True
    assert previa["classificacao_original"] == "impossivel"
    assert "O prazo mudou" in previa["mensagem"]
    assert previa["dados"]["dias_liberados"] == [escolhido]
    assert {evento["inicio"][:10] for evento in previa["dados"]["eventos"]} == {escolhido}
    assert [dia["data"] for dia in supervisor.dias_inteiros_autorizados] == [escolhido]

    resultado = supervisor.confirmar_agendamento(True)
    assert resultado["status"] == "sucesso", resultado
    assert len(criador.criados) == len(previa["dados"]["eventos"])


def test_nao_liberar_nenhum_dia_mantem_o_prazo_original():
    supervisor, criador, prazo = _supervisor_viagem()
    supervisor.preparar_agendamento(prazo, TAREFAS)

    resultado = supervisor.confirmar_autorizacao_dia_inteiro(False)

    assert resultado["classificacao"] == "impossivel"
    assert "prazo_alterado" not in resultado
    assert supervisor.cronograma_pendente is None
    assert criador.criados == []


def test_dia_fora_da_lista_e_recusado_e_a_pergunta_continua_aberta():
    supervisor, _, prazo = _supervisor_viagem()
    supervisor.preparar_agendamento(prazo, TAREFAS)

    resultado = supervisor.confirmar_autorizacao_dia_inteiro(True, ["2099-01-01"])

    assert resultado["status"] == "erro"
    assert supervisor.autorizacao_dia_inteiro_pendente is not None


def test_prazo_igual_nos_dois_casos_nao_marca_alteracao():
    """Sobra tempo antes da viagem: liberar o dia não muda a classificação."""
    supervisor = AgenteSupervisor(
        visualizador=VisualizadorFalso([_dia_inteiro("v1", "Viagem", _dia(3))]),
        criador=CriadorFalso(),
    )
    previa = supervisor.preparar_agendamento(_dia(3).isoformat(), TAREFAS)
    assert previa["status"] == "autorizacao_dia_inteiro"
    assert previa["dados"]["classificacao_original"] == previa["dados"]["classificacao_alternativa"]
    assert [dia["data"] for dia in previa["dados"]["dias"]] == [_dia(3).isoformat()]

    resultado = supervisor.confirmar_autorizacao_dia_inteiro(True, [_dia(3).isoformat()])
    assert resultado["status"] == "confirmacao"
    assert "prazo_alterado" not in resultado


# --- rota ----------------------------------------------------------------------

def _cliente():
    supervisor, criador, prazo = _supervisor_viagem()
    app = FastAPI()
    app.state.supervisor = supervisor
    app.post("/projetos/agendar")(main.agendar_projeto)
    app.post("/projetos/agendar/autorizar-dia-inteiro")(main.autorizar_dia_inteiro)
    app.post("/projetos/agendar/simular-dia-inteiro")(main.simular_dia_inteiro)
    return TestClient(app), prazo


def test_rota_recebe_os_dias_escolhidos():
    cliente, prazo = _cliente()
    previa = cliente.post("/projetos/agendar", json={"prazo": prazo, "tarefas": TAREFAS}).json()
    assert previa["status"] == "autorizacao_dia_inteiro"

    escolhido = _dia(1).isoformat()
    resposta = cliente.post(
        "/projetos/agendar/autorizar-dia-inteiro",
        json={"confirmado": True, "dias": [escolhido]},
    ).json()
    assert resposta["status"] == "confirmacao"
    assert resposta["dados"]["dias_liberados"] == [escolhido]


def test_rota_recusa_data_invalida():
    cliente, _ = _cliente()
    resposta = cliente.post(
        "/projetos/agendar/autorizar-dia-inteiro",
        json={"confirmado": True, "dias": ["15/12"]},
    )
    assert resposta.status_code == 422


# --- chat ----------------------------------------------------------------------

def test_chat_mostra_botoes_com_rotulos_da_permissao():
    import backend.chat as chat

    amanha = _dia(1)
    supervisor = AgenteSupervisor(
        visualizador=VisualizadorFalso([_dia_inteiro("f1", "Feriado", amanha)]),
        criador=CriadorFalso(),
        consultar_llm=_llm("criar", _pedido_criacao(amanha)),
    )
    linhas = [json.loads(linha) for linha in chat.respostas_do_supervisor(supervisor, "Marque estudar amanhã")]
    pedido = [linha for linha in linhas if linha["tipo"] == "pedir_confirmacao"]
    assert pedido == [{
        "tipo": "pedir_confirmacao",
        "rotulos": {"sim": "Agendar mesmo assim", "nao": "Cancelar"},
    }]
    texto = "".join(linha["valor"] for linha in linhas if linha["tipo"] == "token")
    assert "Responda" not in texto and "mesmo assim" in texto


# --- prazo a cada clique no cartão ------------------------------------------

def test_simular_mostra_o_prazo_de_cada_selecao_sem_responder():
    supervisor, criador, prazo = _supervisor_viagem()
    supervisor.preparar_agendamento(prazo, TAREFAS)

    nenhum = supervisor.simular_dias_inteiros([])
    assert nenhum["classificacao"] == "impossivel" and nenhum["prazo_alterado"] is False

    um = supervisor.simular_dias_inteiros([_dia(2).isoformat()])
    assert um["classificacao"] == "tranquilo" and um["prazo_alterado"] is True

    todos = supervisor.simular_dias_inteiros([_dia(n).isoformat() for n in range(4)])
    assert todos["classificacao"] == "tranquilo"

    # A pergunta continua aberta e nada foi agendado.
    assert supervisor.autorizacao_dia_inteiro_pendente is not None
    assert supervisor.cronograma_pendente is None
    assert criador.criados == []

    assert supervisor.simular_dias_inteiros(["2099-01-01"])["status"] == "erro"


def test_simular_sem_pergunta_aberta_da_erro():
    assert AgenteSupervisor(criador=CriadorFalso()).simular_dias_inteiros([])["status"] == "erro"


def test_rota_de_simulacao():
    cliente, prazo = _cliente()
    cliente.post("/projetos/agendar", json={"prazo": prazo, "tarefas": TAREFAS})
    resposta = cliente.post(
        "/projetos/agendar/simular-dia-inteiro", json={"dias": [_dia(1).isoformat()]}
    ).json()
    assert resposta["classificacao"] == "tranquilo"
    assert cliente.post(
        "/projetos/agendar/simular-dia-inteiro", json={"dias": ["15/12"]}
    ).status_code == 422
