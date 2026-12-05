import pytest
from destrava.core.agenda_engine import calcular_livres_com_excecoes
from unittest.mock import MagicMock
from destrava.agents.supervisor import AgenteSupervisor
from datetime import datetime, timedelta

from destrava.tools.visualizar import converter_evento_google
from destrava.core.models import Bloco
from destrava.core import config
from destrava.core.agenda_engine import montar_visualizacao


@pytest.mark.parametrize(
    "transparencia, esperado",
    [
        ("transparent", "transparent"),
        ("opaque", "opaque"),
        (None, "opaque"),
    ]
)
def test_transparencia_evento_dia_inteiro(transparencia, esperado):

    evento = {
        "id": "evento123",
        "summary": "Viagem",
        "start": {"date": "2026-12-14"},
        "end": {"date": "2026-12-21"},
    }

    if transparencia is not None:
        evento["transparency"] = transparencia

    resultado = converter_evento_google(evento)

    assert resultado["tipo"] == "dia_inteiro"
    assert resultado["transparencia"] == esperado

    bloco = Bloco(**resultado)

    assert bloco.transparencia == esperado
    assert bloco.model_dump(mode="json")["transparencia"] == esperado


@pytest.mark.parametrize(
    "transparencia, minutos_esperados",
    [
        ("transparent", 60),
        ("opaque", 0),
        (None, 0),
    ]
)
def test_disponibilidade_dia_inteiro(transparencia, minutos_esperados):

    evento = {
        "id": "evento123",
        "summary": "Viagem",
        "start": {"date": "2026-12-14"},
        "end": {"date": "2026-12-21"},
    }

    if transparencia is not None:
        evento["transparency"] = transparencia

    evento_convertido = converter_evento_google(evento)

    inicio = datetime(
        2026, 12, 15, 10, 0, tzinfo=config.FUSO
    )

    fim = inicio + timedelta(hours=1)

    resultado = montar_visualizacao(
        eventos=[evento_convertido],
        inicio=inicio,
        fim=fim,
        duracao_minima=timedelta(0)
    )

    assert resultado.total_minutos_livres == minutos_esperados
def test_supervisor_calcula_horarios_alternativos():

    inicio = datetime.now(config.FUSO) + timedelta(days=1)
    inicio = inicio.replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    fim = inicio + timedelta(days=1)

    viagem = {
        "id": "viagem123",
        "titulo": "Viagem",
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat(),
        "tipo": "dia_inteiro",
        "transparencia": "opaque"
    }

    visualizador = MagicMock()

    visualizador.executar_json.return_value = {
        "status": "sucesso",
        "dados": {
            "livres": [],
            "total_minutos_livres": 0,
            "ocupados": [viagem]
        }
    }

    supervisor = AgenteSupervisor(
        visualizador=visualizador
    )

    resultado = supervisor.consultar_periodos_projeto(
        prazo=inicio.date().isoformat(),
        tarefas=[{"etapa": 1, "titulo": "Tarefa"}]
    )

    assert resultado["status"] == "sucesso", resultado

    dados = resultado["dados"]

    assert dados["livres"] == []

    assert len(dados["dias_ocupados"]) == 1

    assert dados["dias_ocupados"][0]["id"] == "viagem123"

    assert len(dados["livres_alternativos"]) > 0

    visualizador.executar_json.assert_called_once()
@pytest.mark.parametrize("autorizado", [True, False])
def test_confirmar_autorizacao_dia_inteiro(autorizado):

    criador = MagicMock()

    supervisor = AgenteSupervisor(criador=criador)

    original = {
        "status": "confirmacao",
        "classificacao": "corrido",
        "mensagem": "Prazo CORRIDO.",
        "dados": {
            "eventos": [{"titulo": "Tarefa original"}]
        }
    }

    alternativo = {
        "status": "confirmacao",
        "classificacao": "tranquilo",
        "mensagem": "Prazo TRANQUILO.",
        "dados": {
            "eventos": [{"titulo": "Tarefa alternativa"}]
        }
    }

    viagem = {
        "id": "viagem123",
        "titulo": "Viagem",
        "inicio": datetime(2026, 12, 15, tzinfo=config.FUSO).isoformat(),
        "fim": datetime(2026, 12, 16, tzinfo=config.FUSO).isoformat(),
    }

    supervisor.autorizacao_dia_inteiro_pendente = {
        "original": original,
        "alternativo": alternativo,
        "dias_ocupados": [viagem]
    }

    resultado = supervisor.confirmar_autorizacao_dia_inteiro(
        autorizado
    )

    if autorizado:
        assert resultado["dados"]["eventos"] == alternativo["dados"]["eventos"]
        assert resultado["classificacao"] == "tranquilo"
        # Liberar o dia mudou o prazo: o usuário é avisado para revisar.
        assert resultado["prazo_alterado"] is True
        assert resultado["classificacao_original"] == "corrido"
        assert [dia["id"] for dia in supervisor.dias_inteiros_autorizados] == ["viagem123"]
        assert resultado["dados"]["dias_liberados"] == ["2026-12-15"]
    else:
        assert resultado["dados"]["eventos"] == original["dados"]["eventos"]
        assert "prazo_alterado" not in resultado
        assert supervisor.dias_inteiros_autorizados == []

    assert supervisor.cronograma_pendente == (
        resultado["dados"]["eventos"]
    )

    assert supervisor.autorizacao_dia_inteiro_pendente is None

    criador.executar_json.assert_not_called()
def test_livres_com_excecoes(monkeypatch):

    from datetime import time

    monkeypatch.setattr(config, "HORARIO_ACORDAR", time(6, 0))
    monkeypatch.setattr(config, "HORARIO_DORMIR", time(22, 0))

    inicio = datetime(2026, 12, 15, 0, 0, tzinfo=config.FUSO)
    fim = inicio + timedelta(days=1)

    viagem = {
        "id": "viagem123",
        "titulo": "Viagem",
        "inicio": inicio,
        "fim": fim,
        "tipo": "dia_inteiro",
        "transparencia": "opaque"
    }

    reuniao = {
        "id": "reuniao123",
        "titulo": "Reunião",
        "inicio": inicio + timedelta(hours=10),
        "fim": inicio + timedelta(hours=12),
        "tipo": "evento"
    }

    visualizacao = montar_visualizacao(
        eventos=[viagem, reuniao],
        inicio=inicio,
        fim=fim
    )

    assert visualizacao.total_minutos_livres == 0

    livres = calcular_livres_com_excecoes(
        ocupados=visualizacao.ocupados,
        inicio=inicio,
        fim=fim,
        ids_dia_inteiro_ignorados={"viagem123"},
        duracao_minima=timedelta(0)
    )

    assert len(livres) == 2

    assert livres[0].inicio.hour == 6
    assert livres[0].fim.hour == 10

    assert livres[1].inicio.hour == 12
    assert livres[1].fim.hour == 22

    assert sum(livre.duracao_minutos for livre in livres) == 840

@pytest.mark.parametrize(
    "cenario, esperado",
    [
        ("autorizado", True),
        ("nao_autorizado", False),
        ("novo_evento", False),
        ("reuniao", False),
        ("fora_do_periodo", False)
    ]
)
def test_revalidar_dias_autorizados(
    monkeypatch, cenario, esperado
):

    from datetime import time

    monkeypatch.setattr(config, "HORARIO_ACORDAR", time(6, 0))
    monkeypatch.setattr(config, "HORARIO_DORMIR", time(22, 0))

    inicio = datetime(2026, 12, 15, 10, 0, tzinfo=config.FUSO)
    fim = inicio + timedelta(hours=1)

    tarefa = {
        "titulo": "Tarefa",
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat()
    }

    viagem = {
        "id": "viagem123",
        "tipo": "dia_inteiro",
        "transparencia": "opaque",
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat()
    }

    ocupados = [viagem]

    autorizados = [viagem.copy()]

    if cenario == "nao_autorizado":
        autorizados = []

    elif cenario == "novo_evento":
        ocupados.append({
            **viagem,
            "id": "novo123"
        })

    elif cenario == "reuniao":
        ocupados.append({
            **viagem,
            "id": "reuniao123",
            "tipo": "evento"
        })

    elif cenario == "fora_do_periodo":
        autorizados[0]["fim"] = inicio.isoformat()

    visualizador = MagicMock()

    visualizador.executar_json.return_value = {
        "status": "sucesso",
        "dados": {
            "ocupados": ocupados,
            "livres": []
        }
    }

    supervisor = AgenteSupervisor(
        visualizador=visualizador
    )

    resultado = supervisor.verificar_disponibilidade(
        tarefa,
        dias_autorizados=autorizados
    )

    assert resultado == esperado