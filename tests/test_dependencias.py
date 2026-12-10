"""Dependências editáveis entre etapas e encaixe em ordem livre (sem Google nem Ollama)."""

from datetime import datetime, time, timedelta
from unittest.mock import MagicMock

import pytest

from destrava.agents.supervisor import AgenteSupervisor
from destrava.core import config, pomodoro
from destrava.core.dependencias import (
    com_lista_de_dependencias,
    dependencias_da_tarefa,
    validar_dependencias,
)
from destrava.core.encaixe_pomodoro import encaixar_tarefas_pomodoro

AGORA = datetime(2026, 12, 7, 7, 0, tzinfo=config.FUSO)


def _hora(texto: str, dia: int = 0) -> datetime:
    h, m = map(int, texto.split(":"))
    return datetime.combine(AGORA.date() + timedelta(days=dia), time(h, m), tzinfo=config.FUSO)


def _livre(inicio: str, fim: str, dia: int = 0) -> dict:
    return {"inicio": _hora(inicio, dia).isoformat(), "fim": _hora(fim, dia).isoformat()}


def _tarefa(etapa: int, titulo: str, pontos: int, **campos) -> dict:
    return {"etapa": etapa, "titulo": titulo, "story_points": pontos, **campos}


@pytest.fixture
def agenda_simples(monkeypatch):
    """1 story point = 30 min e sem a reserva diária de 2h, para contas fáceis de ler."""
    monkeypatch.setattr(pomodoro, "MINUTOS_POR_STORY_POINT", 30)
    monkeypatch.setattr(config, "MINIMO_LIVRE_DIA", timedelta(0))


def _horarios(eventos: list[dict]) -> list[tuple[str, str, str]]:
    """(título sem prefixo, início, fim) de cada evento, em ordem cronológica."""
    return [
        (e["titulo"].removeprefix("[Destrava] "), e["inicio"][11:16], e["fim"][11:16])
        for e in eventos
    ]


def _encaixar(tarefas: list[dict], livres: list[dict]) -> list[tuple[str, str, str]]:
    eventos, _ = encaixar_tarefas_pomodoro(tarefas, livres, agora=AGORA, usar_pomodoro=False)
    return _horarios(eventos)


# ---------------------------------------------------------------------------
# Formato das dependências
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tarefa, esperado",
    [
        ({"etapa": 3, "dependencias": [2, 1, 2]}, [1, 2]),
        ({"etapa": 3, "dependencias": []}, []),
        ({"etapa": 3, "dependencia": 2}, [2]),
        ({"etapa": 3, "dependencia": 0}, []),
        ({"etapa": 3, "dependencias": [1], "dependencia": 2}, [1]),  # a lista vence
        ({"etapa": 3}, None),
    ],
)
def test_le_lista_e_formato_antigo(tarefa, esperado):
    assert dependencias_da_tarefa(tarefa) == esperado


@pytest.mark.parametrize(
    "tarefa",
    [{"dependencias": 1}, {"dependencias": [0]}, {"dependencias": ["1"]}, {"dependencias": [True]},
     {"dependencia": -1}, {"dependencia": "1"}],
)
def test_rejeita_formato_invalido(tarefa):
    with pytest.raises(ValueError):
        dependencias_da_tarefa({"etapa": 2, **tarefa})


def test_converte_para_o_formato_atual():
    assert com_lista_de_dependencias({"etapa": 2, "dependencia": 1}) == {"etapa": 2, "dependencias": [1]}
    assert com_lista_de_dependencias({"etapa": 1, "dependencia": 0}) == {"etapa": 1, "dependencias": []}
    assert com_lista_de_dependencias({"etapa": 1}) == {"etapa": 1}


@pytest.mark.parametrize(
    "dependencias, trecho",
    [([3], "não é anterior"), ([2], "não é anterior"), ([9], "não existe")],
)
def test_validacao_aceita_so_etapas_anteriores(dependencias, trecho):
    tarefas = [{"etapa": 1}, {"etapa": 2, "dependencias": dependencias}, {"etapa": 3}]
    with pytest.raises(ValueError, match=trecho):
        validar_dependencias(tarefas)


def test_validacao_aceita_varias_anteriores():
    validar_dependencias([{"etapa": 1}, {"etapa": 2, "dependencias": []}, {"etapa": 3, "dependencias": [1, 2]}])


# ---------------------------------------------------------------------------
# Encaixe em ordem livre
# ---------------------------------------------------------------------------


def test_etapa_independente_ocupa_a_brecha_onde_a_anterior_nao_cabe(agenda_simples):
    # Brecha de 30 min às 8h: a etapa 1 (60 min) não cabe inteira; a 2 (30 min),
    # independente, cabe. A etapa 1 vai inteira para as 9h, sem ser picotada.
    tarefas = [_tarefa(1, "Banco", 2, dependencias=[]), _tarefa(2, "Telas", 1, dependencias=[])]
    livres = [_livre("08:00", "08:30"), _livre("09:00", "11:00")]

    assert _encaixar(tarefas, livres) == [("Telas", "08:00", "08:30"), ("Banco", "09:00", "10:00")]


def test_em_fila_a_mesma_agenda_picota_a_primeira_etapa(agenda_simples):
    # Mesmo cenário, mas a etapa 2 depende da 1: nada de ordem livre.
    tarefas = [_tarefa(1, "Banco", 2, dependencias=[]), _tarefa(2, "Telas", 1, dependencias=[1])]
    livres = [_livre("08:00", "08:30"), _livre("09:00", "11:00")]

    assert _encaixar(tarefas, livres) == [
        ("Banco - Parte 1/2", "08:00", "08:30"),
        ("Banco - Parte 2/2", "09:00", "09:30"),
        ("Telas", "09:30", "10:00"),
    ]


def test_sem_dependencias_informadas_mantem_a_fila(agenda_simples):
    # Planos antigos (sem nenhum campo de dependência) continuam em fila.
    tarefas = [_tarefa(1, "Banco", 2), _tarefa(2, "Telas", 1)]
    livres = [_livre("08:00", "08:30"), _livre("09:00", "11:00")]

    assert [titulo for titulo, *_ in _encaixar(tarefas, livres)] == [
        "Banco - Parte 1/2", "Banco - Parte 2/2", "Telas",
    ]


def test_entre_as_liberadas_vale_a_ordem_original(agenda_simples):
    # As três cabem e nenhuma depende de outra: saem na ordem do plano.
    tarefas = [_tarefa(1, "A", 1, dependencias=[]), _tarefa(2, "B", 1, dependencias=[]),
               _tarefa(3, "C", 1, dependencias=[])]

    assert [t for t, *_ in _encaixar(tarefas, [_livre("08:00", "12:00")])] == ["A", "B", "C"]


def test_etapa_com_duas_dependencias_espera_as_duas(agenda_simples):
    # Exemplo do app de tarefas: 1 banco, 2 API (depende de 1), 3 telas (livre),
    # 4 integração (depende de 2 e 3). A brecha curta das 8h recebe as telas.
    tarefas = [
        _tarefa(1, "Banco", 2, dependencias=[]),
        _tarefa(2, "API", 2, dependencias=[1]),
        _tarefa(3, "Telas", 1, dependencias=[]),
        _tarefa(4, "Integração", 1, dependencias=[2, 3]),
    ]
    livres = [_livre("08:00", "08:30"), _livre("09:00", "12:00")]

    assert _encaixar(tarefas, livres) == [
        ("Telas", "08:00", "08:30"),
        ("Banco", "09:00", "10:00"),
        ("API", "10:00", "11:00"),
        ("Integração", "11:00", "11:30"),
    ]


def test_dependencia_so_libera_quando_a_ultima_parte_termina(agenda_simples):
    # A etapa 2 depende da 1, que fica dividida entre dois dias: a 2 só começa
    # depois da parte final da 1, mesmo havendo espaço livre antes.
    tarefas = [_tarefa(1, "Longa", 3, dependencias=[]), _tarefa(2, "Depois", 1, dependencias=[1])]
    livres = [_livre("08:00", "09:00"), _livre("08:00", "10:00", dia=1)]

    assert _encaixar(tarefas, livres) == [
        ("Longa - Parte 1/2", "08:00", "09:00"),
        ("Longa - Parte 2/2", "08:00", "08:30"),
        ("Depois", "08:30", "09:00"),
    ]


def test_eventos_saem_em_ordem_cronologica(agenda_simples):
    tarefas = [_tarefa(1, "Banco", 2, dependencias=[]), _tarefa(2, "Telas", 1, dependencias=[])]
    eventos, _ = encaixar_tarefas_pomodoro(
        tarefas, [_livre("08:00", "08:30"), _livre("09:00", "11:00")], agora=AGORA, usar_pomodoro=False,
    )
    inicios = [e["inicio"] for e in eventos]
    assert inicios == sorted(inicios)


def test_dependencia_de_etapa_posterior_e_recusada(agenda_simples):
    tarefas = [_tarefa(1, "A", 1, dependencias=[2]), _tarefa(2, "B", 1, dependencias=[])]
    with pytest.raises(ValueError, match="não é anterior"):
        _encaixar(tarefas, [_livre("08:00", "12:00")])


def test_descricao_lista_todas_as_dependencias(agenda_simples):
    tarefas = [
        _tarefa(1, "Banco", 1, dependencias=[]),
        _tarefa(2, "Telas", 1, dependencias=[]),
        _tarefa(3, "Integração", 1, dependencias=[1, 2]),
    ]
    eventos, _ = encaixar_tarefas_pomodoro(tarefas, [_livre("08:00", "12:00")], agora=AGORA, usar_pomodoro=False)

    integracao = next(e for e in eventos if "Integração" in e["titulo"])
    assert "Dependências: Etapa 1 — Banco; Etapa 2 — Telas" in integracao["descricao"]
    assert "Dependência: Nenhuma." in eventos[0]["descricao"]


# ---------------------------------------------------------------------------
# Supervisor (POST /projetos/agendar)
# ---------------------------------------------------------------------------


def _supervisor() -> AgenteSupervisor:
    return AgenteSupervisor(visualizador=MagicMock(), criador=MagicMock(), planejador=MagicMock())


def test_supervisor_aceita_lista_e_converte_formato_antigo():
    tarefas = [
        {"etapa": 1, "titulo": "Banco", "dependencia": 0},
        {"etapa": 2, "titulo": "API", "dependencia": 1},
        {"etapa": 3, "titulo": "Integração", "dependencias": [1, 2]},
    ]
    resposta = _supervisor().receber_planejamento("2026-12-20", tarefas)

    assert resposta["status"] == "sucesso"
    assert [t["dependencias"] for t in resposta["dados"]["tarefas"]] == [[], [1], [1, 2]]
    assert all("dependencia" not in t for t in resposta["dados"]["tarefas"])


@pytest.mark.parametrize("dependencias, trecho", [([3], "não é anterior"), ([7], "não existe")])
def test_supervisor_recusa_dependencia_invalida(dependencias, trecho):
    tarefas = [
        {"etapa": 1, "titulo": "Banco"},
        {"etapa": 2, "titulo": "API", "dependencias": dependencias},
        {"etapa": 3, "titulo": "Integração"},
    ]
    resposta = _supervisor().receber_planejamento("2026-12-20", tarefas)

    assert resposta["status"] == "erro"
    assert trecho in resposta["mensagem"]
