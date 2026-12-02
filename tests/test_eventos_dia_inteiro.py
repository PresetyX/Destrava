import pytest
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