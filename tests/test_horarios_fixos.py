"""Horários fixos (aula, trabalho...) fora do Google Agenda: perfil e aviso de sobreposição."""

import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import chat, perfil
from destrava.agents.supervisor import AgenteSupervisor
from destrava.core import config, horarios_fixos

EMAIL = "pessoa@exemplo.com"
AULA = {"nome": "Aula", "dias": [0, 2, 4], "inicio": "19:00", "fim": "22:30"}
PLANTAO = {"dias": [5], "inicio": "22:00", "fim": "06:00"}  # vira a noite, sem nome


def _segunda_que_vem() -> datetime:
    hoje = datetime.now(config.FUSO).replace(hour=0, minute=0, second=0, microsecond=0)
    return hoje + timedelta(days=7 - hoje.weekday())


SEGUNDA = _segunda_que_vem()


@pytest.fixture
def cliente():
    app = FastAPI()
    app.include_router(perfil.router)
    return TestClient(app)


# --- Validação -------------------------------------------------------------

def test_valida_e_normaliza_os_blocos():
    blocos = horarios_fixos.validar_blocos([{"nome": "  Aula ", "dias": [4, 0, 2, 0], "inicio": "19:00", "fim": "22:30"}])
    assert blocos == [{"nome": "Aula", "dias": [0, 2, 4], "inicio": "19:00", "fim": "22:30"}]


@pytest.mark.parametrize(
    "bloco, mensagem",
    [
        ({"dias": [], "inicio": "19:00", "fim": "20:00"}, "pelo menos um dia"),
        ({"dias": [7], "inicio": "19:00", "fim": "20:00"}, "pelo menos um dia"),
        ({"dias": [True], "inicio": "19:00", "fim": "20:00"}, "pelo menos um dia"),
        ({"dias": [1], "inicio": "7h", "fim": "20:00"}, "Informe o início e o fim"),
        ({"dias": [1], "inicio": "19:00", "fim": "19:00"}, "são iguais"),
    ],
)
def test_bloco_invalido(bloco, mensagem):
    with pytest.raises(ValueError, match=mensagem):
        horarios_fixos.validar_blocos([bloco])


def test_horario_que_vira_a_noite_e_aceito():
    assert horarios_fixos.validar_blocos([PLANTAO]) == [PLANTAO]


# --- Sobreposição ----------------------------------------------------------

def test_sobreposicao_so_nos_dias_marcados():
    noite_de_segunda = (SEGUNDA.replace(hour=20), SEGUNDA.replace(hour=21))
    noite_de_terca = (noite_de_segunda[0] + timedelta(days=1), noite_de_segunda[1] + timedelta(days=1))

    achados = horarios_fixos.sobrepostos(*noite_de_segunda, [AULA])

    assert achados == [{"titulo": "Aula", "inicio": SEGUNDA.replace(hour=19).isoformat(),
                        "fim": SEGUNDA.replace(hour=22, minute=30).isoformat(), "fixo": True}]
    assert horarios_fixos.sobrepostos(*noite_de_terca, [AULA]) == []


def test_encostar_no_fim_nao_e_sobreposicao():
    assert horarios_fixos.sobrepostos(SEGUNDA.replace(hour=22, minute=30), SEGUNDA.replace(hour=23), [AULA]) == []


def test_horario_que_vira_a_noite_pega_a_madrugada_do_dia_seguinte():
    sabado = SEGUNDA + timedelta(days=5)
    domingo_5h = (sabado + timedelta(days=1)).replace(hour=5)

    achados = horarios_fixos.sobrepostos(domingo_5h, domingo_5h + timedelta(minutes=30), [PLANTAO])

    assert [(a["titulo"], a["inicio"]) for a in achados] == [("Horário fixo", sabado.replace(hour=22).isoformat())]


# --- Perfil ----------------------------------------------------------------

def test_salva_le_e_edita_os_horarios_fixos(cliente):
    assert cliente.get("/perfil", params={"email": EMAIL}).json()["horarios_fixos_configurado"] is False

    salvo = cliente.put("/perfil/horarios-fixos", json={"email": EMAIL, "horarios": [AULA, PLANTAO]}).json()
    assert salvo["horarios_fixos_configurado"] is True
    assert salvo["horarios_fixos"] == [AULA, PLANTAO]
    assert config.HORARIOS_FIXOS == [AULA, PLANTAO]  # conta ativa: já vale para o Supervisor

    editado = cliente.put("/perfil/horarios-fixos", json={"email": EMAIL, "horarios": [AULA]}).json()
    assert editado["horarios_fixos"] == [AULA]


def test_nao_tenho_salva_lista_vazia(cliente):
    resumo = cliente.put("/perfil/horarios-fixos", json={"email": EMAIL, "horarios": []}).json()
    assert resumo["horarios_fixos_configurado"] is True and resumo["horarios_fixos"] == []


def test_bloco_invalido_na_rota_e_422(cliente):
    resposta = cliente.put("/perfil/horarios-fixos", json={"email": EMAIL, "horarios": [{**AULA, "dias": []}]})
    assert resposta.status_code == 422
    assert "pelo menos um dia" in resposta.json()["detail"]


def test_restaurar_padroes_mantem_os_horarios_fixos(cliente):
    cliente.put("/perfil/horarios-fixos", json={"email": EMAIL, "horarios": [AULA]})
    resumo = cliente.post("/perfil/restaurar", json={"email": EMAIL}).json()
    assert resumo["horarios_fixos"] == [AULA]


# --- Supervisor e chat -----------------------------------------------------

def _chat(monkeypatch, interpretacao):
    visualizador = MagicMock()
    visualizador.executar_json.return_value = {"status": "sucesso", "dados": {"ocupados": [], "livres": []}}
    criador = MagicMock()
    criador.executar_json.side_effect = lambda e: {"status": "sucesso", "dados": {"evento": {"id": "n1", **e}}}
    supervisor = AgenteSupervisor(visualizador=visualizador, criador=criador)
    monkeypatch.setattr(chat, "perguntar", lambda prompt, formato=None, modelo=None: json.dumps(interpretacao))
    app = FastAPI()
    app.include_router(chat.router)
    app.state.supervisor = supervisor
    return TestClient(app), criador


def _linhas(resposta):
    return [json.loads(l) for l in resposta.text.splitlines() if l.strip()]


def test_agendar_em_horario_fixo_avisa_e_deixa_agendar(monkeypatch):
    config.HORARIOS_FIXOS = [AULA]
    cliente, criador = _chat(monkeypatch, {"acao": "criar", "dados": {
        "titulo": "Estudo", "inicio": SEGUNDA.replace(hour=20).isoformat(), "fim": SEGUNDA.replace(hour=21).isoformat()}})

    linhas = _linhas(cliente.post("/chat/stream", json={"mensagens": [{"papel": "usuario", "conteudo": "x"}]}))

    cartao = next(l["formulario"] for l in linhas if l["tipo"] == "pedir_formulario")
    assert cartao["sobreposicoes"] == [{"titulo": "Aula", "inicio": SEGUNDA.replace(hour=19).isoformat(),
                                        "fim": SEGUNDA.replace(hour=22, minute=30).isoformat(), "fixo": True}]
    texto = "".join(l["valor"] for l in linhas if l["tipo"] == "token")
    assert "um horário fixo seu (que não está no Google Agenda)" in texto
    criador.executar_json.assert_not_called()

    _linhas(cliente.post("/chat/confirmar", json={"confirmado": True}))  # agendar mesmo assim
    criador.executar_json.assert_called_once()


def test_sem_sobreposicao_com_horario_fixo_nao_avisa(monkeypatch):
    config.HORARIOS_FIXOS = [AULA]
    cliente, _ = _chat(monkeypatch, {"acao": "criar", "dados": {
        "titulo": "Estudo", "inicio": SEGUNDA.replace(hour=14).isoformat(), "fim": SEGUNDA.replace(hour=15).isoformat()}})

    linhas = _linhas(cliente.post("/chat/stream", json={"mensagens": [{"papel": "usuario", "conteudo": "x"}]}))

    assert next(l["formulario"] for l in linhas if l["tipo"] == "pedir_formulario")["sobreposicoes"] == []


# --- Planejamento: horário fixo é ocupado, sem pedir permissão -------------

def test_descontar_corta_a_janela_no_horario_fixo():
    janela = [[SEGUNDA.replace(hour=14), SEGUNDA.replace(hour=23)]]
    assert horarios_fixos.descontar(janela, [AULA]) == [
        [SEGUNDA.replace(hour=14), SEGUNDA.replace(hour=19)],
        [SEGUNDA.replace(hour=22, minute=30), SEGUNDA.replace(hour=23)],
    ]
    # Terça não tem aula: a janela fica inteira.
    terca = [[SEGUNDA.replace(hour=14) + timedelta(days=1), SEGUNDA.replace(hour=23) + timedelta(days=1)]]
    assert horarios_fixos.descontar(terca, [AULA]) == terca


def test_planejamento_nao_encaixa_etapa_em_horario_fixo(monkeypatch):
    from destrava.core.encaixe_pomodoro import encaixar_tarefas_pomodoro

    monkeypatch.setattr(config, "HORARIO_ACORDAR", datetime.min.time().replace(hour=7))
    monkeypatch.setattr(config, "HORARIO_DORMIR", datetime.min.time().replace(hour=23, minute=59))
    livres = [{"inicio": SEGUNDA.replace(hour=8).isoformat(), "fim": SEGUNDA.replace(hour=23, minute=59).isoformat()}]
    tarefas = [{"etapa": 1, "titulo": "Protótipo", "story_points": 1, "dependencias": []}]

    sem_fixo, _ = encaixar_tarefas_pomodoro(tarefas, livres, agora=SEGUNDA, usar_pomodoro=False)
    assert datetime.fromisoformat(sem_fixo[0]["inicio"]) == SEGUNDA.replace(hour=8)

    config.HORARIOS_FIXOS = [{"nome": "Trabalho", "dias": [0], "inicio": "08:00", "fim": "12:00"}]
    com_fixo, _ = encaixar_tarefas_pomodoro(tarefas, livres, agora=SEGUNDA, usar_pomodoro=False)
    assert com_fixo and datetime.fromisoformat(com_fixo[0]["inicio"]) >= SEGUNDA.replace(hour=12)
    for evento in com_fixo:
        assert horarios_fixos.sobrepostos(datetime.fromisoformat(evento["inicio"]),
                                          datetime.fromisoformat(evento["fim"])) == []


def test_confirmar_cronograma_em_horario_fixo_nao_cria_nada():
    config.HORARIOS_FIXOS = [AULA]
    criador = MagicMock()
    supervisor = AgenteSupervisor(visualizador=MagicMock(), criador=criador, consultar_llm=lambda _p: "{}")
    supervisor.cronograma_pendente = [{"titulo": "[Destrava] Protótipo",
                                      "inicio": SEGUNDA.replace(hour=20).isoformat(),
                                      "fim": SEGUNDA.replace(hour=21).isoformat()}]

    resposta = supervisor.confirmar_agendamento(True)

    assert resposta["status"] == "erro" and "horário fixo 'Aula'" in resposta["mensagem"]
    criador.executar_json.assert_not_called()
