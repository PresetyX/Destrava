"""Hora livre configurável: tempo mínimo de uma lacuna da agenda para encaixar uma tarefa.

Cobre o perfil (PUT /perfil/hora-livre, retrocompatibilidade com perfis sem o
campo) e o efeito no cálculo dos horários livres e no encaixe Pomodoro.
"""

import json
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import perfil
from destrava.core import config, pomodoro
from destrava.core.agenda_engine import montar_visualizacao
from destrava.core.encaixe_pomodoro import encaixar_tarefas_pomodoro

EMAIL = "pessoa@exemplo.com"
FUSO = config.FUSO


@pytest.fixture
def cliente():
    app = FastAPI()
    app.include_router(perfil.router)
    return TestClient(app)


def _dia(hora: int, minuto: int = 0) -> datetime:
    return datetime(2026, 12, 7, hora, minuto, tzinfo=FUSO)


# Agenda de 9h às 12h com duas brechas: 30 min (9h30-10h) e 45 min (11h15-12h).
EVENTOS = [
    {"id": "1", "titulo": "Aula", "inicio": _dia(9), "fim": _dia(9, 30)},
    {"id": "2", "titulo": "Reunião", "inicio": _dia(10), "fim": _dia(11, 15)},
]


def _brechas() -> list[tuple[str, str]]:
    visualizacao = montar_visualizacao(EVENTOS, _dia(9), _dia(12))
    return [(f"{l.inicio:%H:%M}", f"{l.fim:%H:%M}") for l in visualizacao.livres]


# ---------------------------------------------------------------------------
# Perfil
# ---------------------------------------------------------------------------


def test_perfil_sem_hora_livre_usa_30_minutos(cliente):
    # Perfil salvo antes do campo existir: sono e calibração, sem hora livre.
    perfil.CAMINHO_PERFIS.write_text(
        json.dumps({EMAIL: {"sono": {"dormir": "23:00", "acordar": "07:00"},
                            "calibracao": {"minutos_por_story_point": 40}}}),
        encoding="utf-8",
    )
    perfil.ativar_conta(EMAIL)

    assert config.DURACAO_MINIMA_LIVRE == timedelta(minutes=30)
    resposta = cliente.get("/perfil", params={"email": EMAIL}).json()
    assert resposta["min_free_slot_minutes"] == 30
    assert resposta["min_free_slot_configurado"] is False


def test_salvar_hora_livre_grava_no_perfil_e_aplica(cliente):
    perfil.ativar_conta(EMAIL)

    resposta = cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": 45})

    assert resposta.status_code == 200
    assert resposta.json()["min_free_slot_minutes"] == 45
    assert resposta.json()["min_free_slot_configurado"] is True
    assert perfil.obter_perfil(EMAIL)["min_free_slot_minutes"] == 45
    assert config.DURACAO_MINIMA_LIVRE == timedelta(minutes=45)


def test_hora_livre_volta_ao_entrar_de_novo_e_ao_trocar_de_conta(cliente):
    cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": 60})
    perfil.ativar_conta("outra@exemplo.com")
    assert config.DURACAO_MINIMA_LIVRE == timedelta(minutes=30)

    perfil.ativar_conta(EMAIL)
    assert config.DURACAO_MINIMA_LIVRE == timedelta(minutes=60)


def test_salvar_hora_livre_preserva_sono_e_calibracao(cliente):
    cliente.put("/perfil/sono", json={"email": EMAIL, "dormir": "23:00", "acordar": "07:00"})
    cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": 15})

    salvo = perfil.obter_perfil(EMAIL)
    assert salvo["sono"] == {"dormir": "23:00", "acordar": "07:00"}
    assert salvo["min_free_slot_minutes"] == 15


@pytest.mark.parametrize("minutos", [10, 240])
def test_hora_livre_aceita_os_limites(cliente, minutos):
    resposta = cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": minutos})
    assert resposta.status_code == 200


@pytest.mark.parametrize("minutos", [0, -15, 9, 241, 600])
def test_hora_livre_fora_da_faixa_e_rejeitada(cliente, minutos):
    resposta = cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": minutos})

    assert resposta.status_code == 422
    assert "entre 10 e 240 minutos" in resposta.json()["detail"]
    assert "min_free_slot_minutes" not in perfil.obter_perfil(EMAIL)


@pytest.mark.parametrize("valor", ["45", 45.5, None, True])
def test_hora_livre_exige_inteiro(cliente, valor):
    resposta = cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": valor})
    assert resposta.status_code == 422


def test_hora_livre_sem_conta_exige_login(cliente):
    resposta = cliente.put("/perfil/hora-livre", json={"min_free_slot_minutes": 45})
    assert resposta.status_code == 401


@pytest.mark.parametrize("valor", [5, 999, "45", None, True])
def test_valor_invalido_editado_no_json_cai_no_padrao(valor):
    perfil.CAMINHO_PERFIS.write_text(
        json.dumps({EMAIL: {"min_free_slot_minutes": valor}}), encoding="utf-8"
    )
    perfil.ativar_conta(EMAIL)
    assert config.DURACAO_MINIMA_LIVRE == timedelta(minutes=30)


# ---------------------------------------------------------------------------
# Efeito na agenda e no encaixe
# ---------------------------------------------------------------------------


def test_com_30_minutos_as_duas_brechas_sao_livres():
    assert _brechas() == [("09:30", "10:00"), ("11:15", "12:00")]


def test_com_45_minutos_a_brecha_de_30_nao_e_mais_livre(cliente):
    cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": 45})
    assert _brechas() == [("11:15", "12:00")]


def test_com_15_minutos_brechas_curtas_passam_a_contar(cliente):
    eventos = [
        {"id": "1", "titulo": "Aula", "inicio": _dia(9), "fim": _dia(9, 40)},
        {"id": "2", "titulo": "Reunião", "inicio": _dia(10), "fim": _dia(12)},
    ]
    sem_config = montar_visualizacao(eventos, _dia(9), _dia(12)).livres
    cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": 15})
    com_15 = montar_visualizacao(eventos, _dia(9), _dia(12)).livres

    assert sem_config == []
    assert [(f"{l.inicio:%H:%M}", f"{l.fim:%H:%M}") for l in com_15] == [("09:40", "10:00")]


def test_duracao_minima_explicita_ainda_vence_o_perfil(cliente):
    cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": 120})
    livres = montar_visualizacao(EVENTOS, _dia(9), _dia(12), duracao_minima=timedelta(0)).livres
    assert len(livres) == 2


def _livre(inicio: datetime, fim: datetime) -> dict:
    return {"inicio": inicio.isoformat(), "fim": fim.isoformat()}


def _encaixar_tarefa_de_15_min(monkeypatch) -> list[dict]:
    # São 10h40. Livre das 8h às 11h (sobram 20 min) e das 12h às 14h30.
    # O dia tem mais que a reserva de 2h livres, então os dois blocos contam.
    monkeypatch.setattr(pomodoro, "MINUTOS_POR_STORY_POINT", 15)
    livres = [_livre(_dia(8), _dia(11)), _livre(_dia(12), _dia(14, 30))]
    tarefas = [{"etapa": 1, "titulo": "Tarefa", "story_points": 1}]
    eventos, _ = encaixar_tarefas_pomodoro(tarefas, livres, agora=_dia(10, 40), usar_pomodoro=False)
    return [(e["inicio"][11:16], e["fim"][11:16]) for e in eventos]


def test_encaixe_usa_sobra_que_cabe_na_hora_livre(cliente, monkeypatch):
    cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": 15})
    assert _encaixar_tarefa_de_15_min(monkeypatch) == [("10:40", "10:55")]


def test_encaixe_ignora_sobra_menor_que_a_hora_livre(cliente, monkeypatch):
    # Com 45 min, os 20 min das 10h40 às 11h não são hora livre: vai para 12h.
    cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": 45})
    assert _encaixar_tarefa_de_15_min(monkeypatch) == [("12:00", "12:15")]


# ---------------------------------------------------------------------------
# Restaurar padrões (menu da conta)
# ---------------------------------------------------------------------------


def test_restaurar_volta_sono_hora_livre_e_story_points_ao_padrao(cliente):
    perfil.ativar_conta(EMAIL)
    cliente.put("/perfil/sono", json={"email": EMAIL, "dormir": "01:00", "acordar": "09:00"})
    cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": 90})
    perfil.salvar_calibracao(12, [12] * 10)

    resposta = cliente.post("/perfil/restaurar", json={"email": EMAIL})

    assert resposta.status_code == 200
    corpo = resposta.json()
    assert corpo["sono"] == {"dormir": "22:00", "acordar": "06:00"}
    assert corpo["min_free_slot_minutes"] == 30
    assert corpo["minutos_por_story_point"] == 60
    # Continua configurado: o chat não refaz as perguntas iniciais.
    assert corpo["min_free_slot_configurado"] is True
    assert corpo["calibracao"] is not None
    assert config.DURACAO_MINIMA_LIVRE == timedelta(minutes=30)
    assert config.HORARIO_DORMIR == perfil._PADRAO_DORMIR
    assert pomodoro.MINUTOS_POR_STORY_POINT == 60


def test_restaurar_sobrevive_a_novo_login(cliente):
    perfil.ativar_conta(EMAIL)
    cliente.put("/perfil/hora-livre", json={"email": EMAIL, "min_free_slot_minutes": 90})
    cliente.post("/perfil/restaurar", json={"email": EMAIL})

    perfil.ativar_conta("outra@exemplo.com")
    perfil.ativar_conta(EMAIL)

    assert config.DURACAO_MINIMA_LIVRE == timedelta(minutes=30)
    assert pomodoro.MINUTOS_POR_STORY_POINT == 60


def test_restaurar_sem_conta_exige_login(cliente):
    assert cliente.post("/perfil/restaurar", json={}).status_code == 401
