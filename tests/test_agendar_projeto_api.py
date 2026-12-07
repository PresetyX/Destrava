"""Rotas /projetos/agendar e /projetos/agendar/confirmar (Supervisor com agentes falsos)."""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.chat as chat
import backend.main as main
from backend.database import buscar_storypoints_evento
from destrava.agents.supervisor import AgenteSupervisor
from destrava.core import config, pomodoro

TAREFAS = [
    {"etapa": 1, "titulo": "Login", "objetivo": "x", "entregaveis": "y", "demonstracao": "z", "dependencia": 0, "story_points": 5},
    {"etapa": 2, "titulo": "Cadastro", "objetivo": "x", "entregaveis": "y", "demonstracao": "z", "dependencia": 1, "story_points": 3},
]


class VisualizadorFalso:
    def __init__(self, livres):
        self.livres = livres

    def executar_json(self, pedido, incluir_ocupados=False):
        return {"status": "sucesso", "dados": {"livres": self.livres, "total_minutos_livres": 0, "ocupados":[]}}


class CriadorFalso:
    def __init__(self):
        self.criados = []

    def executar_json(self, evento):
        criado = {"id": f"e{len(self.criados) + 1}", **evento}
        self.criados.append(criado)
        return {"status": "sucesso", "dados": {"evento": criado}}


def _cliente(livres):
    app = FastAPI()
    app.include_router(chat.router)
    criador = CriadorFalso()
    supervisor = AgenteSupervisor(visualizador=VisualizadorFalso(livres), criador=criador)
    supervisor.verificar_disponibilidade = lambda evento: True
    app.state.supervisor = supervisor
    app.post("/projetos/agendar")(main.agendar_projeto)
    app.post("/projetos/agendar/confirmar")(main.confirmar_agendamento)
    return TestClient(app), criador


def _amanha(hora):
    dia = datetime.now(config.FUSO) + timedelta(days=1)
    return dia.replace(hour=hora, minute=0, second=0, microsecond=0).isoformat()


def _prazo():
    return (datetime.now(config.FUSO) + timedelta(days=3)).date().isoformat()


def test_prevê_classifica_e_cria():
    cliente, criador = _cliente([{"inicio": _amanha(8), "fim": _amanha(18), "duracao_minutos": 600}])
    previa = cliente.post(
        "/projetos/agendar",
        json={"prazo": _prazo(), "tarefas": TAREFAS},
    ).json()
    assert previa["status"] == "confirmacao"
    assert previa["classificacao"] in ("tranquilo", "corrido")
    assert len(previa["dados"]["eventos"]) == 2
    assert criador.criados == []  # nada é criado antes do "sim"

    resultado = cliente.post("/projetos/agendar/confirmar", json={"confirmado": True}).json()
    assert resultado["status"] == "sucesso"
    assert len(criador.criados) == 2
    assert buscar_storypoints_evento("e1") == 5
    assert buscar_storypoints_evento("e2") == 3
    assert [evento["story_points"] for evento in resultado["dados"]["eventos_criados"]] == [5, 3]

    # Outro "sim" não repete a criação.
    de_novo = cliente.post("/projetos/agendar/confirmar", json={"confirmado": True}).json()
    assert de_novo["status"] == "erro"
    assert len(criador.criados) == 2


def test_sem_horario_livre_o_prazo_e_impossivel():
    cliente, criador = _cliente([])
    previa = cliente.post(
        "/projetos/agendar", json={"prazo": _prazo(), "tarefas": TAREFAS}
    ).json()
    assert previa["status"] == "erro"
    assert previa["classificacao"] == "impossivel"
    assert criador.criados == []


def test_cancelar_nao_cria_nada():
    cliente, criador = _cliente([{"inicio": _amanha(8), "fim": _amanha(18), "duracao_minutos": 600}])
    cliente.post("/projetos/agendar", json={"prazo": _prazo(), "tarefas": TAREFAS})
    resultado = cliente.post("/projetos/agendar/confirmar", json={"confirmado": False}).json()
    assert resultado["status"] == "cancelado"
    assert criador.criados == []


def _tarefas_editadas(dependencias_cadastro):
    """Como o frontend envia depois do card: "dependencias" (lista) no lugar de "dependencia"."""
    return [
        {"etapa": 1, "titulo": "Login", "objetivo": "x", "entregaveis": "y", "demonstracao": "z",
         "dependencias": [], "story_points": 5},
        {"etapa": 2, "titulo": "Cadastro", "objetivo": "x", "entregaveis": "y", "demonstracao": "z",
         "dependencias": dependencias_cadastro, "story_points": 1},
    ]


def _titulos_da_previa(cliente, tarefas):
    # Brecha curta às 8h (só o Cadastro, de 20 min, cabe inteiro) e uma longa às 10h.
    previa = cliente.post("/projetos/agendar", json={"prazo": _prazo(), "tarefas": tarefas}).json()
    assert previa["status"] == "confirmacao", previa
    return [evento["titulo"].removeprefix("[Destrava] ").removesuffix(" (Pomodoro)") for evento in previa["dados"]["eventos"]]


def _livres_com_brecha_curta():
    return [
        {"inicio": _amanha(8), "fim": _amanha(9), "duracao_minutos": 60},
        {"inicio": _amanha(10), "fim": _amanha(18), "duracao_minutos": 480},
    ]


def test_dependencias_editadas_liberam_ordem_livre(monkeypatch):
    monkeypatch.setattr(pomodoro, "MINUTOS_POR_STORY_POINT", 20)
    cliente, _ = _cliente(_livres_com_brecha_curta())

    # Sem dependência, o Cadastro (cabe inteiro) entra primeiro na brecha das 8h;
    # o Login, que não cabe inteiro, aproveita a sobra e continua às 10h.
    assert _titulos_da_previa(cliente, _tarefas_editadas([])) == ["Cadastro", "Login - Parte 1/2", "Login - Parte 2/2"]


def test_dependencia_marcada_mantem_a_ordem(monkeypatch):
    monkeypatch.setattr(pomodoro, "MINUTOS_POR_STORY_POINT", 20)
    cliente, _ = _cliente(_livres_com_brecha_curta())

    titulos = _titulos_da_previa(cliente, _tarefas_editadas([1]))
    assert titulos[-1] == "Cadastro"
    assert all(titulo.startswith("Login") for titulo in titulos[:-1])


def test_dependencia_de_etapa_posterior_e_recusada_na_rota():
    cliente, criador = _cliente(_livres_com_brecha_curta())
    tarefas = _tarefas_editadas([])
    tarefas[0]["dependencias"] = [2]

    resposta = cliente.post("/projetos/agendar", json={"prazo": _prazo(), "tarefas": tarefas}).json()

    assert resposta["status"] == "erro"
    assert "não é anterior" in resposta["mensagem"]
    assert criador.criados == []
