"""Regressões da divisão mínima baseada na calibração do perfil ativo."""
from datetime import datetime, time, timedelta

import pytest

from destrava.core import config, pomodoro
from destrava.core.encaixe_pomodoro import SemEspacoPomodoro, encaixar_tarefas_pomodoro


@pytest.fixture(autouse=True)
def perfil_controlado(monkeypatch):
    monkeypatch.setattr(config, "HORARIO_ACORDAR", time(6))
    monkeypatch.setattr(config, "HORARIO_DORMIR", time(22))
    monkeypatch.setattr(config, "HORARIOS_FIXOS", [])
    monkeypatch.setattr(config, "DURACAO_MINIMA_LIVRE", timedelta(minutes=30))
    monkeypatch.setattr(config, "MINIMO_LIVRE_DIA", timedelta(hours=2))
    monkeypatch.setattr(pomodoro, "MINUTOS_POR_STORY_POINT", 60)


AGORA = datetime(2026, 12, 9, 6, tzinfo=config.FUSO)


def janela(dia, inicio, fim):
    data = AGORA.date() + timedelta(days=dia)
    return {
        "inicio": datetime.combine(data, time.fromisoformat(inicio), tzinfo=config.FUSO).isoformat(),
        "fim": datetime.combine(data, time.fromisoformat(fim), tzinfo=config.FUSO).isoformat(),
    }


def tarefa(pontos=1, etapa=1, dependencias=None):
    return {"etapa": etapa, "titulo": f"Tarefa {etapa}", "story_points": pontos,
            "dependencias": dependencias or []}


def duracao(evento):
    return int((datetime.fromisoformat(evento["fim"]) - datetime.fromisoformat(evento["inicio"])).total_seconds() // 60)


def horario(evento):
    return tuple(datetime.fromisoformat(evento[c]).strftime("%H:%M") for c in ("inicio", "fim"))


def focos(detalhes):
    return [sum(s["duracao_minutos"] for s in d["sessoes"] if s["tipo"] == "foco") for d in detalhes]


def test_exemplo_50_e_30_minutos_vira_30_e_30():
    # As duas horas à noite garantem a reserva diária já exigida pelo sistema.
    livres = [janela(0, "11:00", "11:50"), janela(0, "12:30", "13:00"), janela(0, "18:00", "20:00")]
    eventos, detalhes = encaixar_tarefas_pomodoro([tarefa()], livres, agora=AGORA, usar_pomodoro=False)
    assert detalhes == []
    assert [horario(e) for e in eventos] == [("11:00", "11:30"), ("12:30", "13:00")]
    assert sum(map(duracao, eventos)) == 60
    assert 200 - sum(map(duracao, eventos)) >= 120
    assert "Parte 1/2" in eventos[0]["titulo"]
    assert "Parte 2/2" in eventos[1]["titulo"]


def test_calibracao_lida_novamente_a_cada_encaixe(monkeypatch):
    livres = [janela(0, "08:00", "11:10"), janela(1, "08:00", "10:45")]
    eventos, _ = encaixar_tarefas_pomodoro([tarefa()], livres, agora=AGORA, usar_pomodoro=False)
    assert [duracao(e) for e in eventos] == [60]
    monkeypatch.setattr(pomodoro, "MINUTOS_POR_STORY_POINT", 90)
    eventos, _ = encaixar_tarefas_pomodoro([tarefa()], livres, agora=AGORA, usar_pomodoro=False)
    assert [duracao(e) for e in eventos] == [45, 45]
    assert datetime.fromisoformat(eventos[0]["inicio"]).date() != datetime.fromisoformat(eventos[1]["inicio"]).date()


def test_tarefa_maior_pode_ter_mais_de_duas_partes(monkeypatch):
    monkeypatch.setattr(pomodoro, "MINUTOS_POR_STORY_POINT", 90)
    livres = [janela(0, "08:00", "12:00"), janela(1, "08:00", "12:20"), janela(2, "08:00", "10:45")]
    eventos, _ = encaixar_tarefas_pomodoro([tarefa(3)], livres, agora=AGORA, usar_pomodoro=False)
    assert [duracao(e) for e in eventos] == [120, 105, 45]
    assert sum(map(duracao, eventos)) == 270


def test_brecha_utilizavel_de_cinco_minutos_e_ignorada():
    livres = [janela(0, "08:00", "10:05"), janela(1, "08:00", "11:00")]
    eventos, _ = encaixar_tarefas_pomodoro([tarefa()], livres, agora=AGORA, usar_pomodoro=False)
    assert [duracao(e) for e in eventos] == [60]
    assert datetime.fromisoformat(eventos[0]["inicio"]).date() == AGORA.date() + timedelta(days=1)


def test_pomodoro_minimo_se_refere_ao_foco_e_nao_ao_calendario():
    livres = [janela(0, "11:00", "11:50"), janela(0, "12:30", "13:05"), janela(0, "18:00", "20:00")]
    eventos, detalhes = encaixar_tarefas_pomodoro([tarefa()], livres, agora=AGORA)
    assert focos(detalhes) == [30, 30]
    assert [duracao(e) for e in eventos] == [35, 35]
    assert [horario(e) for e in eventos] == [("11:00", "11:35"), ("12:30", "13:05")]
    assert 205 - sum(map(duracao, eventos)) >= 120


def test_dependencia_so_libera_depois_da_ultima_parte():
    livres = [janela(0, "11:00", "11:50"), janela(0, "12:30", "13:00"),
              janela(0, "15:00", "16:00"), janela(0, "18:00", "20:00")]
    eventos, _ = encaixar_tarefas_pomodoro([tarefa(), tarefa(etapa=2, dependencias=[1])], livres, agora=AGORA, usar_pomodoro=False)
    assert [horario(e) for e in eventos] == [("11:00", "11:30"), ("12:30", "13:00"), ("15:00", "16:00")]
    assert "Tarefa 2" in eventos[-1]["titulo"]
    assert sum(map(duracao, eventos)) == 120


def test_sem_janela_minima_retorna_falha_em_vez_de_fragmentos(monkeypatch):
    monkeypatch.setattr(pomodoro, "MINUTOS_POR_STORY_POINT", 90)
    livres = [janela(dia, "08:00", "10:30") for dia in range(3)]
    with pytest.raises(SemEspacoPomodoro):
        encaixar_tarefas_pomodoro([tarefa()], livres, agora=AGORA, usar_pomodoro=False)


def test_arredondamento_para_cima(monkeypatch):
    monkeypatch.setattr(pomodoro, "MINUTOS_POR_STORY_POINT", 75)
    livres = [janela(0, "08:00", "11:55"), janela(1, "08:00", "10:38")]
    eventos, _ = encaixar_tarefas_pomodoro([tarefa(2)], livres, agora=AGORA, usar_pomodoro=False)
    assert [duracao(e) for e in eventos] == [112, 38]
    assert sum(map(duracao, eventos)) == 150


def test_tarefa_inteira_nao_e_dividida_desnecessariamente():
    eventos, detalhes = encaixar_tarefas_pomodoro([tarefa()], [janela(0, "08:00", "12:00")], agora=AGORA)
    assert len(eventos) == 1
    assert focos(detalhes) == [60]
    assert duracao(eventos[0]) == 70
    assert "Parte" not in eventos[0]["titulo"]
