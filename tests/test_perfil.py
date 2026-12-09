from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import perfil
from destrava.agents.supervisor import _horario_acordado
from destrava.core import config, pomodoro
from destrava.core.agenda_engine import gerar_blocos_sono
from destrava.core.encaixe_pomodoro import encaixar_tarefas_pomodoro, periodo_acordado
from destrava.core.horario import (
    interpretar_duracao,
    interpretar_horario,
    numero_sem_unidade,
    opcoes_de_horario,
    relogio_sem_unidade,
)

EMAIL = "pessoa@exemplo.com"


@pytest.fixture
def cliente():
    app = FastAPI()
    app.include_router(perfil.router)
    return TestClient(app)


@pytest.mark.parametrize(
    "texto, tipo, esperado",
    [
        ("23h", "dormir", time(23)),
        ("23:30", "dormir", time(23, 30)),
        ("11 da noite", "dormir", time(23)),
        ("onze e meia", "dormir", time(23, 30)),
        ("23h e meia", "dormir", time(23, 30)),
        ("meia-noite", "dormir", time(0)),
        ("1 da manhã", "dormir", time(1)),
        ("lá pelas 2", "dormir", time(2)),
        ("10", "dormir", time(22)),
        ("7h", "acordar", time(7)),
        ("6:30", "acordar", time(6, 30)),
        ("sete e meia", "acordar", time(7, 30)),
        ("meio-dia", "acordar", time(12)),
        ("1 da tarde", "acordar", time(13)),
    ],
)
def test_interpretar_horario(texto, tipo, esperado):
    assert interpretar_horario(texto, tipo) == esperado


@pytest.mark.parametrize("texto", ["não sei", "cedo", "25h"])
def test_interpretar_horario_sem_hora_valida(texto):
    assert interpretar_horario(texto, "dormir") is None


@pytest.mark.parametrize(
    "texto, minutos",
    [
        ("2h", 120), ("1h30", 90), ("90 min", 90), ("meia hora", 30),
        ("uma hora e meia", 90), ("1 hora e 20", 80), ("2,5 horas", 150),
        ("1 dia", 480), ("3", 180), ("45", 45), ("1:15", 75), ("30m", 30),
    ],
)
def test_interpretar_duracao(texto, minutos):
    assert interpretar_duracao(texto) == minutos


def test_interpretar_duracao_sem_numero():
    assert interpretar_duracao("não faço ideia") is None


def test_perfil_novo_nao_tem_sono_nem_calibracao(cliente):
    corpo = cliente.get("/perfil", params={"email": EMAIL}).json()

    assert corpo["sono"] is None
    assert corpo["calibracao"] is None
    assert corpo["minutos_por_story_point"] == 60


def test_perfil_sem_conta_pede_login(cliente):
    assert cliente.get("/perfil").status_code == 401


def test_tutorial_exibe_uma_vez_por_conta_mesmo_em_acessos_simultaneos(cliente):
    perfil.ativar_conta(EMAIL)

    with ThreadPoolExecutor(max_workers=2) as executor:
        pedidos = [
            executor.submit(cliente.post, "/perfil/tutorial", json={"email": EMAIL})
            for _ in range(2)
        ]
        respostas = [pedido.result() for pedido in pedidos]

    assert all(resposta.status_code == 200 for resposta in respostas)
    assert sorted(resposta.json()["exibir"] for resposta in respostas) == [False, True]

    outra_conta = "outra@exemplo.com"
    perfil.ativar_conta(outra_conta)
    assert cliente.post("/perfil/tutorial", json={"email": outra_conta}).json() == {"exibir": True}

    perfil.ativar_conta(EMAIL)
    assert cliente.post("/perfil/restaurar", json={"email": EMAIL}).status_code == 200
    assert cliente.post("/perfil/tutorial", json={"email": EMAIL}).json() == {"exibir": False}


def test_tutorial_importa_exibicao_anterior_preservando_o_perfil(cliente):
    perfil.ativar_conta(EMAIL)
    assert cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": 45}).status_code == 200

    resposta = cliente.post("/perfil/tutorial", json={"email": EMAIL.upper(), "ja_exibido": True})

    assert resposta.json() == {"exibir": False}
    assert cliente.post("/perfil/tutorial", json={"email": EMAIL}).json() == {"exibir": False}
    assert cliente.get("/perfil").json()["min_free_slot_minutes"] == 45


def test_tutorial_so_registra_para_a_conta_ativa(cliente):
    assert cliente.post("/perfil/tutorial", json={"email": EMAIL}).status_code == 401

    perfil.ativar_conta("outra@exemplo.com")
    assert cliente.post("/perfil/tutorial", json={"email": EMAIL}).status_code == 403
    assert perfil.obter_perfil(EMAIL) == {}


def test_salvar_sono_grava_na_conta_e_aplica(cliente):
    perfil.ativar_conta(EMAIL)

    resposta = cliente.put("/perfil/sono", json={"email": EMAIL, "dormir": "23:30", "acordar": "7 da manhã"})

    assert resposta.status_code == 200
    assert resposta.json()["sono"] == {"dormir": "23:30", "acordar": "07:00"}
    assert config.HORARIO_DORMIR == time(23, 30)
    assert config.HORARIO_ACORDAR == time(7)
    # Continua salvo ao trocar de conta e voltar.
    perfil.ativar_conta("outra@exemplo.com")
    assert config.HORARIO_DORMIR == time(22)
    perfil.ativar_conta(EMAIL)
    assert config.HORARIO_ACORDAR == time(7)


@pytest.mark.parametrize(
    "dormir, acordar, trecho",
    [("abacaxi", "7h", "Não entendi o horário de dormir"), ("23h", "1h", "entre 3 e 14 horas")],
)
def test_salvar_sono_rejeita_entrada_invalida(cliente, dormir, acordar, trecho):
    resposta = cliente.put("/perfil/sono", json={"email": EMAIL, "dormir": dormir, "acordar": acordar})

    assert resposta.status_code == 422
    assert trecho in resposta.json()["detail"]


def test_interpretar_rota(cliente):
    assert cliente.post("/perfil/interpretar", json={"texto": "11 da noite", "tipo": "dormir"}).json() == {"valor": "23:00"}
    assert cliente.post("/perfil/interpretar", json={"texto": "1h30", "tipo": "duracao"}).json() == {"valor": 90}
    assert cliente.post("/perfil/interpretar", json={"texto": "sei lá", "tipo": "acordar"}).json() == {"valor": None}


# ---------------------------------------------------------------------------
# Respostas ambíguas: o chat pergunta em vez de adivinhar
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "texto, esperado",
    [
        ("10 hrs", ["10:00", "22:00"]),  # o caso relatado: antes virava 22h sem perguntar
        ("10", ["10:00", "22:00"]),
        ("dez horas", ["10:00", "22:00"]),
        ("10:30", ["10:30", "22:30"]),
        ("12", ["12:00", "00:00"]),
        ("11 da noite", ["23:00"]),
        ("10 da manhã", ["10:00"]),
        ("23h", ["23:00"]),
        ("1", ["01:00"]),
        ("meia-noite", ["00:00"]),
        ("abacaxi", []),
    ],
)
def test_opcoes_de_horario_para_dormir(texto, esperado):
    assert [f"{h:%H:%M}" for h in opcoes_de_horario(texto, "dormir")] == esperado


@pytest.mark.parametrize("texto", ["7h", "10", "6:30", "8 da manhã"])
def test_acordar_nunca_e_ambiguo(texto):
    assert len(opcoes_de_horario(texto, "acordar")) == 1


@pytest.mark.parametrize(
    "texto, esperado",
    [("10", 10), ("3", 3), ("uns 3", 3), ("3,5", 3.5), ("dez", 10),
     ("10 min", None), ("2h", None), ("1 dia", None), ("1:30", None), ("meia hora", None), ("não sei", None),
     ("20 s", None)],
)
def test_numero_sem_unidade(texto, esperado):
    assert numero_sem_unidade(texto) == esperado


def test_rota_pergunta_manha_ou_noite_para_dormir(cliente):
    resposta = cliente.post("/perfil/interpretar", json={"texto": "10 hrs", "tipo": "dormir"}).json()
    assert resposta == {"valor": None, "opcoes": ["10:00", "22:00"]}


@pytest.mark.parametrize("botao, esperado", [("10h da manhã", "10:00"), ("22h", "22:00"), ("meia-noite", "00:00"), ("meio-dia", "12:00")])
def test_botoes_da_pergunta_de_sono_tem_leitura_unica(cliente, botao, esperado):
    resposta = cliente.post("/perfil/interpretar", json={"texto": botao, "tipo": "dormir"}).json()
    assert resposta == {"valor": esperado}


def test_rota_pede_unidade_na_calibracao(cliente):
    assert cliente.post("/perfil/interpretar", json={"texto": "10", "tipo": "duracao"}).json() == {
        "valor": None, "sem_unidade": 10,
    }
    assert cliente.post("/perfil/interpretar", json={"texto": "3,5", "tipo": "duracao"}).json()["sem_unidade"] == 3.5


@pytest.mark.parametrize("botao, minutos", [("10 min", 10), ("10 horas", 600), ("10 dias", 4800), ("3,5 horas", 210)])
def test_botoes_de_unidade_da_calibracao(cliente, botao, minutos):
    assert cliente.post("/perfil/interpretar", json={"texto": botao, "tipo": "duracao"}).json() == {"valor": minutos}


@pytest.mark.parametrize(
    "texto, esperado",
    [("2:20", (2, 20)), ("0:45", (0, 45)), ("uns 1:30", (1, 30)), ("10:05", (10, 5)),
     ("2:20h", None), ("2:20 min", None), ("2h20", None), ("20", None), ("2:75", None), ("não sei", None)],
)
def test_relogio_sem_unidade(texto, esperado):
    assert relogio_sem_unidade(texto) == esperado


@pytest.mark.parametrize("tipo", ["duracao", "minutos"])
def test_rota_pergunta_horas_ou_minutos_no_formato_de_relogio(cliente, tipo):
    """"2:20" é 2h20 ou 2 min e 20 s? Calibração e hora livre perguntam do mesmo jeito."""
    assert cliente.post("/perfil/interpretar", json={"texto": "2:20", "tipo": tipo}).json() == {
        "valor": None, "relogio": [2, 20],
    }


def test_hora_livre_pergunta_a_unidade_do_numero_solto(cliente):
    assert cliente.post("/perfil/interpretar", json={"texto": "50", "tipo": "minutos"}).json() == {
        "valor": None, "sem_unidade": 50,
    }


@pytest.mark.parametrize("tipo", ["duracao", "minutos"])
@pytest.mark.parametrize(
    "botao, minutos",
    [("2h20", 140), ("2 min e 20 s", 2), ("45 min", 45), ("45 s", 1), ("1h", 60), ("1 min", 1), ("50 min", 50),
     ("50 horas", 3000), ("1 hora", 60), ("1h30", 90)],
)
def test_botoes_das_perguntas_de_duracao_tem_leitura_unica(cliente, tipo, botao, minutos):
    assert cliente.post("/perfil/interpretar", json={"texto": botao, "tipo": tipo}).json() == {"valor": minutos}


def test_calibracao_fica_no_perfil_da_conta_ativa():
    perfil.ativar_conta(EMAIL)

    perfil.salvar_calibracao(42.4, [42, None])

    assert pomodoro.MINUTOS_POR_STORY_POINT == 42
    perfil.ativar_conta(None)
    assert pomodoro.MINUTOS_POR_STORY_POINT == 60
    perfil.ativar_conta(EMAIL)
    assert pomodoro.MINUTOS_POR_STORY_POINT == 42


def test_calibracao_descarta_resposta_fora_da_curva():
    # 30 min/SP em quase tudo; um "1000 minutos" para 1 SP não arrasta a média.
    media = perfil.calcular_minutos_por_story_point([90, 150, 1000, 60], [3, 5, 1, 2])

    assert media == pytest.approx(30)


def test_sono_depois_da_meia_noite(monkeypatch):
    monkeypatch.setattr(config, "HORARIO_DORMIR", time(1, 0))
    monkeypatch.setattr(config, "HORARIO_ACORDAR", time(9, 0))
    dia = date(2026, 11, 20)

    acordar, dormir = periodo_acordado(dia)
    assert (acordar.hour, dormir.day, dormir.hour) == (9, 21, 1)
    # 23h-0h30 ainda é acordado; 2h-3h é sono.
    assert _horario_acordado(datetime(2026, 11, 20, 23, tzinfo=config.FUSO), datetime(2026, 11, 21, 0, 30, tzinfo=config.FUSO))
    assert not _horario_acordado(datetime(2026, 11, 21, 2, tzinfo=config.FUSO), datetime(2026, 11, 21, 3, tzinfo=config.FUSO))
    blocos = gerar_blocos_sono(datetime(2026, 11, 20, 0, tzinfo=config.FUSO), datetime(2026, 11, 21, 0, tzinfo=config.FUSO))
    assert [(b.inicio.hour, b.fim.hour) for b in blocos] == [(1, 9)]


def test_encaixe_respeita_o_sono_do_perfil(monkeypatch):
    monkeypatch.setattr(config, "HORARIO_DORMIR", time(23, 0))
    monkeypatch.setattr(config, "HORARIO_ACORDAR", time(9, 0))
    agora = datetime(2026, 11, 20, 0, 0, tzinfo=config.FUSO)
    livres = [{"inicio": "2026-11-20T00:00:00-03:00", "fim": "2026-11-21T00:00:00-03:00"}]

    eventos, _ = encaixar_tarefas_pomodoro([{"titulo": "Tarefa", "story_points": 1}], livres, agora=agora)

    assert eventos[0]["inicio"].startswith("2026-11-20T09:00")


def test_tempo_real_entra_na_media_da_conta_e_passa_a_valer():
    perfil.ativar_conta(EMAIL)
    perfil.salvar_calibracao(40, [40, 80, None])  # 2 respostas conhecidas = peso 2

    nova = perfil.registrar_tempo_real(70)

    assert nova == 50  # (40 x 2 + 70) / 3
    assert pomodoro.MINUTOS_POR_STORY_POINT == 50
    calibracao = perfil.obter_perfil(EMAIL)["calibracao"]
    assert calibracao["observacoes"] == 3 and calibracao["respostas"] == [40, 80, None]
    perfil.ativar_conta(None)
    perfil.ativar_conta(EMAIL)
    assert pomodoro.MINUTOS_POR_STORY_POINT == 50


def test_tempo_real_sem_calibracao_parte_do_padrao_e_respeita_os_limites():
    perfil.ativar_conta(EMAIL)

    assert perfil.registrar_tempo_real(100) == 80  # (60 x 1 + 100) / 2
    assert perfil.registrar_tempo_real(5000) == perfil.MINUTOS_SP_MAXIMO
