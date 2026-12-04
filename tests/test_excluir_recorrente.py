from unittest.mock import MagicMock

import pytest

from destrava.tools.excluir import _truncar_recurrence, excluir_evento_agenda


def test_trunca_rrule_e_remove_rdate_selecionadas_e_futuras():
    recorrencia = [
        "RRULE:FREQ=WEEKLY;BYDAY=MO,WE",
        "RDATE;TZID=America/Sao_Paulo:20261111T100000,20261125T100000",
    ]

    resultado = _truncar_recurrence(
        recorrencia, "2026-11-18T10:00:00-03:00"
    )

    assert resultado == [
        "RRULE:FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20261118T125959Z",
        "RDATE;TZID=America/Sao_Paulo:20261111T100000",
    ]


def test_recorrencia_count_nao_e_truncada_com_regra_incorreta():
    with pytest.raises(ValueError, match="COUNT"):
        _truncar_recurrence(
            ["RRULE:FREQ=DAILY;COUNT=10"],
            "2026-11-18T10:00:00-03:00",
        )


def test_exclui_ocorrencias_futuras_atualizando_a_regra_da_serie():
    recurrence = ["RRULE:FREQ=WEEKLY;BYDAY=MO,WE"]
    servico = MagicMock()
    servico.events.return_value.get.return_value.execute.return_value = {
        "id": "serie-1",
        "summary": "Reunião",
        "start": {"dateTime": "2026-11-04T10:00:00-03:00"},
        "recurrence": recurrence,
    }

    resultado = excluir_evento_agenda(
        "serie-1",
        servico=servico,
        escopo="esta_e_seguintes",
        inicio_original="2026-11-18T10:00:00-03:00",
    )

    assert resultado["sucesso"] is True
    servico.events.return_value.patch.assert_called_once_with(
        calendarId="primary",
        eventId="serie-1",
        body={"recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20261118T125959Z"]},
    )
    servico.events.return_value.delete.assert_not_called()
