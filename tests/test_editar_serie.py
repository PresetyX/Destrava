"""Edição de evento recorrente no Editar: o mesmo escopo da exclusão."""

from datetime import datetime, timedelta, time

import pytest

from destrava.core import config
from destrava.tools.editar import AgenteEditar

AMANHA = datetime.now(config.FUSO).date() + timedelta(days=1)
SERIE_INICIO = datetime.combine(AMANHA - timedelta(days=14), time(10), tzinfo=config.FUSO)
OCORRENCIA = datetime.combine(AMANHA, time(10), tzinfo=config.FUSO)


class _Req:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class ServicoSerie:
    """Google Calendar falso: uma série semanal e o que foi criado/alterado."""

    def __init__(self, falhar_patch=False):
        self.banco = {"serie": {
            "id": "serie", "summary": "Aula", "description": "Sala 3",
            "start": {"dateTime": SERIE_INICIO.isoformat(), "timeZone": "America/Sao_Paulo"},
            "end": {"dateTime": (SERIE_INICIO + timedelta(hours=1)).isoformat(),
                    "timeZone": "America/Sao_Paulo"},
            "recurrence": ["RRULE:FREQ=WEEKLY"],
        }}
        self.patches, self.inseridos, self.excluidos = [], [], []
        self.falhar_patch = falhar_patch

    def events(self):
        return self

    def get(self, calendarId, eventId):
        return _Req(lambda: dict(self.banco[eventId]))

    def patch(self, calendarId, eventId, body):
        def aplicar():
            if self.falhar_patch:
                raise RuntimeError("falhou")
            self.patches.append((eventId, body))
            self.banco[eventId] = {**self.banco[eventId], **body}
            return dict(self.banco[eventId])
        return _Req(aplicar)

    def insert(self, calendarId, body):
        def criar():
            evento = {**body, "id": f"nova{len(self.inseridos)}"}
            self.inseridos.append(evento)
            self.banco[evento["id"]] = evento
            return evento
        return _Req(criar)

    def delete(self, calendarId, eventId):
        return _Req(lambda: self.excluidos.append(eventId))


def _pedido(escopo, **extra):
    return {"id": "serie", "escopo": escopo,
            "inicio_ocorrencia": OCORRENCIA.isoformat(),
            "fim_ocorrencia": (OCORRENCIA + timedelta(hours=1)).isoformat(),
            "inicio_original": OCORRENCIA.isoformat(), **extra}


def test_todas_desloca_a_serie_inteira_pelo_mesmo_tanto():
    servico = ServicoSerie()
    novo = OCORRENCIA + timedelta(hours=4)

    resposta = AgenteEditar(servico).executar_json(_pedido(
        "todas", inicio=novo.isoformat(), fim=(novo + timedelta(hours=2)).isoformat()))

    assert resposta["status"] == "sucesso"
    corpo = servico.patches[0][1]
    assert datetime.fromisoformat(corpo["start"]["dateTime"]) == SERIE_INICIO + timedelta(hours=4)
    assert datetime.fromisoformat(corpo["end"]["dateTime"]) == SERIE_INICIO + timedelta(hours=6)
    assert not servico.inseridos


def test_todas_muda_a_regra_na_serie_e_nao_na_ocorrencia():
    servico = ServicoSerie()

    AgenteEditar(servico).executar_json(_pedido("todas", recurrence=["RRULE:FREQ=WEEKLY;BYDAY=FR"]))

    assert servico.patches == [("serie", {"recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=FR"]})]


def test_esta_e_seguintes_encerra_a_serie_e_cria_outra_a_partir_da_ocorrencia():
    servico = ServicoSerie()

    resposta = AgenteEditar(servico).executar_json(_pedido("esta_e_seguintes", titulo="Aula nova"))

    assert resposta["status"] == "sucesso"
    nova = servico.inseridos[0]
    assert nova["summary"] == "Aula nova" and nova["description"] == "Sala 3"
    assert nova["recurrence"] == ["RRULE:FREQ=WEEKLY"]
    assert datetime.fromisoformat(nova["start"]["dateTime"]) == OCORRENCIA
    id_serie, corpo = servico.patches[0]
    assert id_serie == "serie" and corpo["recurrence"][0].startswith("RRULE:FREQ=WEEKLY;UNTIL=")
    assert resposta["dados"]["evento"]["titulo"] == "Aula nova"


def test_esta_e_seguintes_na_primeira_ocorrencia_e_a_serie_toda():
    servico = ServicoSerie()

    AgenteEditar(servico).executar_json({**_pedido("esta_e_seguintes", titulo="X"),
                                         "inicio_original": SERIE_INICIO.isoformat()})

    assert servico.patches == [("serie", {"summary": "X"})]
    assert not servico.inseridos


def test_falha_ao_encerrar_a_serie_desfaz_a_nova():
    servico = ServicoSerie(falhar_patch=True)

    resposta = AgenteEditar(servico).executar_json(_pedido("esta_e_seguintes", titulo="X"))

    assert resposta["status"] == "erro"
    assert servico.excluidos == ["nova0"]


def test_so_esta_ocorrencia_nao_aceita_mudar_a_regra():
    resposta = AgenteEditar(ServicoSerie()).executar_json(
        {"id": "inst", "escopo": "ocorrencia", "recurrence": ["RRULE:FREQ=DAILY"]})

    assert resposta["status"] == "erro"
    assert "série" in resposta["erro"]["mensagem"]
