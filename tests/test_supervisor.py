
"""Testes do Supervisor do Destrava.

Os testes utilizam simulações (mocks).
Não acessam o Google Calendar nem executam o Ollama.
"""

import json
from datetime import date, datetime, timedelta, time, timezone
from unittest.mock import MagicMock

import pytest

from destrava.agents.supervisor import AgenteSupervisor
from destrava.core import config


# Gera um evento de teste para amanhã.
def evento_teste():
    amanha = datetime.now(config.FUSO).date() + timedelta(days=1)

    inicio = datetime.combine(
        amanha, time(10, 0), tzinfo=config.FUSO
    )

    fim = datetime.combine(
        amanha, time(11, 0), tzinfo=config.FUSO
    )

    return {
        "titulo": "Reunião",
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat()
    }


# Simula a interpretação da LLM.
def simular_llm(acao, dados=None, pergunta=None):
    resposta = {
        "acao": acao,
        "dados": dados,
        "pergunta": pergunta
    }

    return lambda prompt: json.dumps(resposta)


# Simula o Agente Visualizar com horário livre.
def simular_visualizador():
    visualizador = MagicMock()

    def consultar(dados, **_opcoes):
        return {
            "status": "sucesso",
            "dados": {
                "ocupados": [],
                "livres": [
                    {
                        "inicio": dados["inicio"],
                        "fim": dados["fim"],
                        "duracao_minutos": 60
                    }
                ],
                "total_minutos_livres": 60
            }
        }

    visualizador.executar_json.side_effect = consultar

    return visualizador


# Simula o Agente Criar com sucesso.
def simular_criador():
    criador = MagicMock()

    def criar(dados):
        return {
            "status": "sucesso",
            "dados": {
                "evento": {
                    "id": "123",
                    "titulo": dados["titulo"],
                    "inicio": dados["inicio"],
                    "fim": dados["fim"]
                }
            }
        }

    criador.executar_json.side_effect = criar

    return criador


def simular_eventos(eventos):
    visualizador = MagicMock()
    visualizador.executar_json.return_value = {
        "status": "sucesso",
        "dados": {"ocupados": eventos},
    }
    return visualizador


# TESTE 1 - Verifica a consulta da agenda.
def test_visualizar_encaminha_json_ao_agente():
    evento = evento_teste()
    visualizador = simular_visualizador()

    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        consultar_llm=simular_llm(
            "visualizar",
            {
                "inicio": evento["inicio"],
                "fim": evento["fim"]
            }
        )
    )

    resposta = supervisor.executar(
        "Quais horários tenho livres amanhã?"
    )

    assert resposta["status"] == "sucesso"
    assert resposta["acao"] == "visualizar"

    visualizador.executar_json.assert_called_once()


def test_visualizar_eventos_marcados_pede_ocupados_e_omite_blocos_de_sono():
    evento = evento_teste()
    inicio = datetime.fromisoformat(evento["inicio"]).replace(hour=0)
    fim = inicio + timedelta(days=1)
    visualizador = MagicMock()
    visualizador.executar_json.return_value = {
        "status": "sucesso",
        "dados": {
            "livres": [],
            "total_minutos_livres": 0,
            "ocupados": [
                {
                    "id": "e1",
                    "titulo": "Reunião",
                    "inicio": evento["inicio"],
                    "fim": evento["fim"],
                    "tipo": "evento",
                },
                {
                    "id": "sono",
                    "titulo": "Sono",
                    "inicio": inicio.isoformat(),
                    "fim": (inicio + timedelta(hours=8)).isoformat(),
                    "tipo": "sono",
                },
            ],
        },
    }
    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        consultar_llm=simular_llm(
            "visualizar",
            {"inicio": inicio.isoformat(), "fim": fim.isoformat(), "tipo": "eventos"},
        ),
    )

    resposta = supervisor.executar("O que tenho agendado amanhã?")

    assert resposta["status"] == "sucesso"
    assert "Reunião" in resposta["mensagem"]
    assert "Sono" not in resposta["mensagem"]
    assert [evento["id"] for evento in resposta["dados"]["eventos"]] == ["e1"]
    visualizador.executar_json.assert_called_once_with(
        {"inicio": inicio.isoformat(), "fim": fim.isoformat()},
        incluir_ocupados=True,
    )


def test_visualizar_conflitos_mostra_intervalo_e_eventos_envolvidos():
    inicio = datetime.fromisoformat(evento_teste()["inicio"])
    fim = inicio + timedelta(hours=1)
    evento_a = {
        "id": "a",
        "titulo": "Reunião",
        "inicio": inicio.isoformat(),
        "fim": (inicio + timedelta(hours=2)).isoformat(),
        "tipo": "evento",
    }
    evento_b = {
        "id": "b",
        "titulo": "Aula",
        "inicio": fim.isoformat(),
        "fim": (fim + timedelta(hours=2)).isoformat(),
        "tipo": "evento",
    }
    visualizador = MagicMock()
    visualizador.executar_json.return_value = {
        "status": "sucesso",
        "dados": {
            "ocupados": [evento_a, evento_b],
            "conflitos": [{
                "ids_eventos": ["a", "b"],
                "inicio_sobreposicao": fim.isoformat(),
                "fim_sobreposicao": (inicio + timedelta(hours=2)).isoformat(),
            }],
        },
    }
    periodo_inicio = inicio.replace(hour=0, minute=0)
    periodo_fim = periodo_inicio + timedelta(days=1)
    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        consultar_llm=simular_llm(
            "visualizar",
            {
                "inicio": periodo_inicio.isoformat(),
                "fim": periodo_fim.isoformat(),
                "tipo": "conflitos",
            },
        ),
    )

    resposta = supervisor.executar("Quais eventos estão em conflito amanhã?")

    assert resposta["status"] == "sucesso"
    assert "Reunião e Aula" in resposta["mensagem"]
    assert "das 11:00 às 12:00" in resposta["mensagem"]
    assert resposta["dados"]["conflitos"][0]["eventos"] == [evento_a, evento_b]
    visualizador.executar_json.assert_called_once_with(
        {"inicio": periodo_inicio.isoformat(), "fim": periodo_fim.isoformat()},
        incluir_ocupados=True,
        incluir_conflitos=True,
    )


def test_visualizar_conflitos_informa_quando_nao_ha_sobreposicoes():
    inicio = datetime.fromisoformat(evento_teste()["inicio"]).replace(hour=0, minute=0)
    fim = inicio + timedelta(days=1)
    visualizador = MagicMock()
    visualizador.executar_json.return_value = {
        "status": "sucesso",
        "dados": {"ocupados": [], "conflitos": []},
    }
    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        consultar_llm=simular_llm(
            "visualizar",
            {"inicio": inicio.isoformat(), "fim": fim.isoformat(), "tipo": "conflitos"},
        ),
    )

    resposta = supervisor.executar("Tenho algum evento em conflito amanhã?")

    assert resposta["status"] == "sucesso"
    assert "Não encontrei eventos em conflito" in resposta["mensagem"]
    assert resposta["dados"] == {"conflitos": []}


def test_consulta_do_planejador_mantem_visualizacao_de_horarios_livres():
    visualizador = MagicMock()
    visualizador.executar_json.return_value = {
        "status": "sucesso",
        "dados": {"livres": [], "total_minutos_livres": 0, "ocupados": []},
    }
    prazo = (datetime.now(config.FUSO).date() + timedelta(days=3)).isoformat()
    supervisor = AgenteSupervisor(visualizador=visualizador)

    resposta = supervisor.consultar_periodos_projeto(
        prazo,
        tarefas=[{"etapa": 1, "titulo": "Tarefa"}],
    )

    assert resposta["status"] == "sucesso"
    visualizador.executar_json.assert_called_once()
    assert visualizador.executar_json.call_args.kwargs == {    "incluir_ocupados": True}

# TESTE 2 - Verifica pedidos sem informações suficientes.
def test_pedido_ambiguo_nao_consulta_google():
    visualizador = MagicMock()

    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        consultar_llm=simular_llm(
            "esclarecer",
            pergunta="Para qual dia deseja consultar a agenda?"
        )
    )

    resposta = supervisor.executar("Estou livre?")

    assert resposta["status"] == "esclarecimento"

    visualizador.executar_json.assert_not_called()


# TESTE 3 - Verifica criação com informações incompletas.
def test_criacao_incompleta_pede_esclarecimento():
    visualizador = MagicMock()
    criador = MagicMock()

    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        criador=criador,
        consultar_llm=simular_llm(
            "criar",
            dados=None
        )
    )

    resposta = supervisor.executar(
        "Cria uma reunião amanhã"
    )

    assert resposta["status"] == "esclarecimento"

    criador.executar_json.assert_not_called()


# TESTE 4 - Verifica se o Supervisor pede confirmação.
def test_criacao_pede_confirmacao():
    evento = evento_teste()
    criador = simular_criador()

    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        criador=criador,
        consultar_llm=simular_llm("criar", evento)
    )

    resposta = supervisor.executar(
        "Crie uma reunião amanhã das 10h às 11h"
    )

    assert resposta["status"] == "confirmacao"
    assert supervisor.evento_pendente is not None

    # Ainda não pode criar o evento.
    criador.executar_json.assert_not_called()


# TESTE 5 - Verifica a confirmação com "sim".
def test_confirmacao_sim_cria_evento():
    evento = evento_teste()
    criador = simular_criador()

    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        criador=criador,
        consultar_llm=simular_llm("criar", evento)
    )

    supervisor.executar(
        "Crie uma reunião amanhã das 10h às 11h"
    )

    resposta = supervisor.executar("sim")

    assert resposta["status"] == "sucesso"
    assert resposta["acao"] == "criar"

    criador.executar_json.assert_called_once_with(evento)

    assert supervisor.evento_pendente is None


def test_criacao_recorrente_preserva_as_linhas_ate_confirmacao():
    hoje = datetime.now(config.FUSO).date()
    dias_ate_segunda = (0 - hoje.weekday()) % 7 or 7
    inicio = datetime.combine(
        hoje + timedelta(days=dias_ate_segunda), time(10), tzinfo=config.FUSO
    )
    evento = {
        "titulo": "Reunião",
        "inicio": inicio.isoformat(),
        "fim": (inicio + timedelta(hours=1)).isoformat(),
        "recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=MO"],
    }
    criador = simular_criador()
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        criador=criador,
        consultar_llm=simular_llm("criar", evento),
    )

    confirmacao = supervisor.executar("Crie uma reunião toda segunda-feira")
    assert confirmacao["status"] == "confirmacao"
    assert "Toda seg, 10h–11h" in confirmacao["mensagem"]
    assert supervisor.evento_pendente["recurrence"] == evento["recurrence"]

    resposta = supervisor.executar("sim")
    assert resposta["status"] == "sucesso"
    criador.executar_json.assert_called_once_with(evento)


def test_cria_eventos_independentes_em_lote_com_cartao_por_evento():
    hoje = datetime.now(config.FUSO).date()
    datas = [hoje + timedelta(days=2), hoje + timedelta(days=3)]
    eventos = [
        {
            "titulo": "Teste",
            "inicio": datetime.combine(dia, time(18), tzinfo=config.FUSO).isoformat(),
            "fim": datetime.combine(dia, time(19), tzinfo=config.FUSO).isoformat(),
        }
        for dia in datas
    ]
    criador = MagicMock()
    criador.executar_json.side_effect = [
        {
            "status": "sucesso",
            "dados": {"evento": {"id": f"evt-{i}", **evento}},
        }
        for i, evento in enumerate(eventos, start=1)
    ]
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        criador=criador,
        consultar_llm=simular_llm("criar", {"eventos": eventos}),
    )

    confirmacao = supervisor.executar(
        f"Crie Teste nos dias {datas[0]:%d/%m/%Y} e {datas[1]:%d/%m/%Y}, "
        "das 18h às 19h"
    )
    assert confirmacao["status"] == "confirmacao"
    assert confirmacao["formulario"]["acao"] == "criar"
    assert confirmacao["formulario"]["inicio"] == eventos[0]["inicio"]
    criador.executar_json.assert_not_called()

    inicio_corrigido = datetime.combine(
        datas[0], time(19), tzinfo=config.FUSO
    ).isoformat()
    fim_corrigido = datetime.combine(
        datas[0], time(20), tzinfo=config.FUSO
    ).isoformat()
    proxima = supervisor._confirmar_lote(
        True, {"inicio": inicio_corrigido, "fim": fim_corrigido}
    )
    assert proxima["status"] == "confirmacao"
    assert proxima["formulario"]["inicio"] == eventos[1]["inicio"]
    assert criador.executar_json.call_count == 1

    resposta = supervisor._confirmar_lote(True)
    assert resposta["status"] == "sucesso"
    assert len(resposta["dados"]["eventos"]) == 2
    assert criador.executar_json.call_count == 2
    assert criador.executar_json.call_args_list[0].args[0]["inicio"] == inicio_corrigido
    assert criador.executar_json.call_args_list[0].args[0]["fim"] == fim_corrigido


def test_cancelar_evento_do_lote_pula_para_o_proximo_cartao():
    hoje = datetime.now(config.FUSO).date()
    eventos = [
        {
            "titulo": f"Evento {indice + 1}",
            "inicio": datetime.combine(hoje + timedelta(days=indice + 1), time(10), tzinfo=config.FUSO).isoformat(),
            "fim": datetime.combine(hoje + timedelta(days=indice + 1), time(11), tzinfo=config.FUSO).isoformat(),
        }
        for indice in range(2)
    ]
    criador = simular_criador()
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        criador=criador,
        consultar_llm=simular_llm("criar", {"eventos": eventos}),
    )
    supervisor.executar("Crie dois eventos")

    proxima = supervisor._confirmar_lote(False)
    assert proxima["status"] == "confirmacao"
    assert proxima["formulario"]["titulo"] == "Evento 2"
    assert criador.executar_json.call_count == 0

    resposta = supervisor._confirmar_lote(True)
    assert resposta["status"] == "parcial"
    assert criador.executar_json.call_count == 1


def test_edita_lote_com_cartao_individual_para_cada_evento():
    hoje = datetime.now(config.FUSO).date()
    dias = [hoje + timedelta(days=2), hoje + timedelta(days=3)]
    eventos_agenda = [
        {
            "id": f"evt-{indice}",
            "titulo": f"Evento {indice}",
            "inicio": datetime.combine(dia, time(10), tzinfo=config.FUSO).isoformat(),
            "fim": datetime.combine(dia, time(11), tzinfo=config.FUSO).isoformat(),
            "tipo": "evento",
        }
        for indice, dia in enumerate(dias, start=1)
    ]
    alteracoes = [
        {
            "inicio": datetime.combine(dia, time(12), tzinfo=config.FUSO).isoformat(),
            "fim": datetime.combine(dia, time(13), tzinfo=config.FUSO).isoformat(),
        }
        for dia in dias
    ]
    pedido = {
        "eventos": [
            {
                "titulo_evento": evento["titulo"],
                "data_evento": dia.isoformat(),
                "alteracoes": alteracao,
            }
            for evento, dia, alteracao in zip(eventos_agenda, dias, alteracoes)
        ]
    }
    editor = MagicMock()
    editor.executar_json.side_effect = lambda entrada: {
        "status": "sucesso",
        "dados": {"evento": {**eventos_agenda[int(entrada["id"][-1]) - 1], **entrada}},
    }
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos(eventos_agenda),
        editor=editor,
        consultar_llm=simular_llm("editar", pedido),
    )

    confirmacao = supervisor.executar("Edite dois eventos")
    assert confirmacao["formulario"]["acao"] == "editar"
    assert confirmacao["formulario"]["inicio"] == alteracoes[0]["inicio"]
    assert confirmacao["formulario"]["fim"] == alteracoes[0]["fim"]

    proxima = supervisor._confirmar_lote(True)
    assert proxima["status"] == "confirmacao"
    assert proxima["formulario"]["evento"]["inicio"] == eventos_agenda[1]["inicio"]
    assert proxima["formulario"]["inicio"] == alteracoes[1]["inicio"]
    assert editor.executar_json.call_count == 1

    inicio_corrigido = datetime.combine(
        dias[1], time(14), tzinfo=config.FUSO
    ).isoformat()
    fim_corrigido = datetime.combine(
        dias[1], time(15), tzinfo=config.FUSO
    ).isoformat()
    resposta = supervisor._confirmar_lote(
        True, {"inicio": inicio_corrigido, "fim": fim_corrigido}
    )
    assert resposta["status"] == "sucesso"
    assert editor.executar_json.call_count == 2
    assert editor.executar_json.call_args_list[1].args[0]["inicio"] == inicio_corrigido
    assert editor.executar_json.call_args_list[1].args[0]["fim"] == fim_corrigido


def test_recorrencia_semanal_ajusta_inicio_ao_primeiro_dia_escolhido():
    hoje = datetime.now(config.FUSO).date()
    inicio_janela = date(hoje.year, 12, 31)
    if inicio_janela <= hoje:
        inicio_janela = date(hoje.year + 1, 12, 31)
    inicio = datetime.combine(inicio_janela, time(10), tzinfo=config.FUSO)
    evento = {
        "titulo": "Fim de semana",
        "inicio": inicio.isoformat(),
        "fim": (inicio + timedelta(hours=1)).isoformat(),
    }
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        consultar_llm=simular_llm("criar", evento),
    )

    resposta = supervisor.executar(
        "Crie um evento todo sábado e domingo a partir do dia 31/12 "
        "até dia 30/1, com o nome Fim de semana, das 10h até as 11h"
    )

    assert resposta["status"] == "confirmacao"
    criado = supervisor.evento_pendente
    primeiro_sabado = inicio_janela + timedelta(
        days=(5 - inicio_janela.weekday()) % 7
    )
    assert datetime.fromisoformat(criado["inicio"]).date() == primeiro_sabado
    assert criado["recurrence"][0].startswith(
        "RRULE:FREQ=WEEKLY;BYDAY=SA,SU;UNTIL="
    )


def test_recorrencia_estruturada_pela_llm_e_validada_sem_reinterpretar_regex(monkeypatch):
    hoje = datetime.now(config.FUSO).date()
    inicio_data = date(hoje.year, 12, 31)
    if inicio_data <= hoje:
        inicio_data = date(hoje.year + 1, 12, 31)
    inicio = datetime.combine(inicio_data, time(10), tzinfo=config.FUSO)
    limite = date(inicio_data.year + 1, 1, 30)
    ate_utc = (
        datetime.combine(limite + timedelta(days=1), time.min, tzinfo=config.FUSO)
        - timedelta(seconds=1)
    ).astimezone(timezone.utc)
    evento = {
        "titulo": "Fim de semana",
        "inicio": inicio.isoformat(),
        "fim": (inicio + timedelta(hours=1)).isoformat(),
        "recurrence": [
            f"RRULE:FREQ=WEEKLY;BYDAY=SA,SU;UNTIL={limite:%Y%m%d}"
        ],
    }
    monkeypatch.setattr(
        "destrava.agents.supervisor._interpretar_recurrence",
        lambda *args: pytest.fail("A RRULE estruturada deveria ser a fonte de interpretação."),
    )
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        consultar_llm=simular_llm("criar", evento),
    )

    resposta = supervisor.executar(
        f"Crie um evento aos sábados e domingos a partir do dia {inicio_data:%d/%m} "
        f"até o dia {limite:%d/%m}, chamado Fim de semana, das 10h ate as 11h"
    )

    assert resposta["status"] == "confirmacao"
    assert "Toda sáb e dom, 10h–11h" in resposta["mensagem"]
    assert supervisor.evento_pendente["recurrence"][0].startswith(
        "RRULE:FREQ=WEEKLY;BYDAY=SA,SU;UNTIL="
    )
    assert supervisor.evento_pendente["recurrence"][0].endswith(
        f"UNTIL={ate_utc:%Y%m%dT%H%M%SZ}"
    )


def test_recorrencia_llm_normaliza_data_final_para_a_data_pedida():
    hoje = datetime.now(config.FUSO).date()
    inicio_data = date(hoje.year, 12, 31)
    if inicio_data <= hoje:
        inicio_data = date(hoje.year + 1, 12, 31)
    inicio = datetime.combine(inicio_data, time(10), tzinfo=config.FUSO)
    limite = date(inicio_data.year + 1, 1, 30)
    ate_utc = (
        datetime.combine(limite + timedelta(days=1), time.min, tzinfo=config.FUSO)
        - timedelta(seconds=1)
    ).astimezone(timezone.utc)
    evento = {
        "titulo": "Fim de semana",
        "inicio": inicio.isoformat(),
        "fim": (inicio + timedelta(hours=1)).isoformat(),
        "recurrence": [
            f"RRULE:FREQ=WEEKLY;BYDAY=SA,SU;UNTIL={limite:%Y%m%d}T025959Z"
        ],
    }
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        consultar_llm=simular_llm("criar", evento),
    )

    resposta = supervisor.executar(
        f"Crie Fim de semana todo sábado e domingo a partir de {inicio_data:%d/%m} "
        f"até {limite:%d/%m}, das 10h às 11h"
    )

    assert resposta["status"] == "confirmacao"
    assert supervisor.evento_pendente["recurrence"] == [
        f"RRULE:FREQ=WEEKLY;BYDAY=SA,SU;UNTIL={ate_utc:%Y%m%dT%H%M%SZ}"
    ]


@pytest.mark.parametrize("modelo_inclui_recurrence", [True, False])
def test_recorrencia_ate_final_do_mes_usa_ultimo_dia_mesmo_sem_ser_dia_selecionado(
    monkeypatch, modelo_inclui_recurrence
):
    class DataFixa(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 9, 13, 44, tzinfo=tz or config.FUSO)

    monkeypatch.setattr("destrava.agents.supervisor.datetime", DataFixa)
    inicio_modelo = datetime(2026, 12, 18, 9, tzinfo=config.FUSO)
    evento = {
        "titulo": "Sexta",
        "inicio": inicio_modelo.isoformat(),
        "fim": (inicio_modelo + timedelta(hours=1)).isoformat(),
    }
    if modelo_inclui_recurrence:
        evento["recurrence"] = ["RRULE:FREQ=WEEKLY;BYDAY=FR"]
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        criador=simular_criador(),
        consultar_llm=simular_llm("criar", evento),
    )

    resposta = supervisor.executar(
        'Crie um evento toda sexta que vá das 9h às 10h e chame "Sexta" '
        "até o final do mês"
    )

    assert resposta["status"] == "confirmacao"
    inicio = datetime.fromisoformat(supervisor.evento_pendente["inicio"])
    assert inicio.date() == date(2026, 12, 11)
    assert supervisor.evento_pendente["recurrence"] == [
        "RRULE:FREQ=WEEKLY;BYDAY=FR;UNTIL=20270101T025959Z"
    ]


@pytest.mark.parametrize("mudar_horario", [False, True])
def test_cartao_de_recorrencia_aplica_dias_periodo_e_horarios_escolhidos(mudar_horario):
    hoje = datetime.now(config.FUSO).date()
    dias_ate_sabado = (5 - hoje.weekday()) % 7 or 7
    inicio_original = hoje + timedelta(days=dias_ate_sabado)
    limite_original = inicio_original + timedelta(days=30)
    inicio = datetime.combine(inicio_original, time(10), tzinfo=config.FUSO)
    evento = {
        "titulo": "Fim de semana",
        "inicio": inicio.isoformat(),
        "fim": (inicio + timedelta(hours=1)).isoformat(),
        "recurrence": [
            f"RRULE:FREQ=WEEKLY;BYDAY=SA,SU;UNTIL={limite_original:%Y%m%d}"
        ],
    }
    criador = simular_criador()
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        criador=criador,
        consultar_llm=simular_llm("criar", evento),
    )

    confirmacao = supervisor.executar("Crie Fim de semana aos sábados e domingos")
    formulario = confirmacao["formulario"]
    assert formulario["recurrence_config"] == {
        "frequency": "WEEKLY",
        "interval": 1,
        "weekdays": ["SA", "SU"],
        "until": limite_original.isoformat(),
    }

    inicio_escolhido = inicio_original + timedelta(days=7 if mudar_horario else 0)
    limite_escolhido = inicio_original + timedelta(days=35 if mudar_horario else 37)
    inicio_escolhido_dt = datetime.combine(
        inicio_escolhido, time(11 if mudar_horario else 10), tzinfo=config.FUSO
    )
    fim_escolhido_dt = inicio_escolhido_dt + timedelta(hours=1)
    limite_utc = (
        datetime.combine(limite_escolhido + timedelta(days=1), time.min, tzinfo=config.FUSO)
        - timedelta(seconds=1)
    ).astimezone(timezone.utc)
    resposta = supervisor.confirmar_evento(
        True,
        {
            "inicio": inicio_escolhido_dt.strftime("%Y-%m-%dT%H:%M"),
            "fim": fim_escolhido_dt.strftime("%Y-%m-%dT%H:%M"),
            "recurrence_config": {
                "frequency": "WEEKLY",
                "interval": 1,
                "weekdays": ["SA"],
                "until": limite_escolhido.isoformat(),
            },
        },
    )

    assert resposta["status"] == "sucesso"
    enviado = criador.executar_json.call_args.args[0]
    assert enviado["inicio"] == inicio_escolhido_dt.isoformat()
    assert enviado["fim"] == fim_escolhido_dt.isoformat()
    assert enviado["recurrence"] == [
        "RRULE:FREQ=WEEKLY;BYDAY=SA;"
        f"UNTIL={limite_utc:%Y%m%dT%H%M%SZ}"
    ]


def test_recorrencia_semanal_ate_26_de_dezembro_inclui_o_dia_final():
    hoje = datetime.now(config.FUSO).date()
    inicio = datetime.combine(hoje, time(10), tzinfo=config.FUSO)
    limite = date(hoje.year, 12, 26)
    if limite < hoje:
        limite = date(hoje.year + 1, 12, 26)
    limite_incorreto = (
        datetime.combine(limite, time.min, tzinfo=config.FUSO)
        - timedelta(seconds=1)
    ).astimezone(timezone.utc)
    evento = {
        "titulo": "Fim de semana",
        "inicio": inicio.isoformat(),
        "fim": (inicio + timedelta(hours=1)).isoformat(),
        "recurrence": [
            "RRULE:FREQ=WEEKLY;BYDAY=SA,SU;"
            f"UNTIL={limite_incorreto:%Y%m%dT%H%M%SZ}"
        ],
    }
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        consultar_llm=simular_llm("criar", evento),
    )

    resposta = supervisor.executar(
        "Crie um evento todo sábado e domingo a partir de hoje até o dia "
        f"{limite.day} de dezembro, com o nome Fim de semana, das 10h ate as 11h"
    )

    limite_correto = (
        datetime.combine(limite + timedelta(days=1), time.min, tzinfo=config.FUSO)
        - timedelta(seconds=1)
    ).astimezone(timezone.utc)
    assert resposta["status"] == "confirmacao"
    assert supervisor.evento_pendente["recurrence"] == [
        "RRULE:FREQ=WEEKLY;BYDAY=SA,SU;"
        f"UNTIL={limite_correto:%Y%m%dT%H%M%SZ}"
    ]


@pytest.mark.parametrize(
    ("frequencia", "regra", "resumo", "tipo_data"),
    [
        ("todos os dias", "RRULE:FREQ=DAILY", "Todos os dias", "amanha"),
        ("cada terça e quinta", "RRULE:FREQ=WEEKLY;BYDAY=TU,TH", "Toda ter e qui", "terca"),
        ("todo dia 15 de cada mês", "RRULE:FREQ=MONTHLY;BYMONTHDAY=15", "Todo dia 15", "dia_15"),
    ],
)
def test_supervisor_interpreta_recorrencia_e_resume_ate_data(
    frequencia, regra, resumo, tipo_data
):
    hoje = datetime.now(config.FUSO).date()
    if tipo_data == "amanha":
        data_inicio = hoje + timedelta(days=1)
    elif tipo_data == "terca":
        dias_ate_terca = (1 - hoje.weekday()) % 7 or 7
        data_inicio = hoje + timedelta(days=dias_ate_terca)
    else:
        mes = hoje.month + (hoje.day >= 15)
        ano = hoje.year + (mes > 12)
        data_inicio = hoje.replace(year=ano, month=(mes - 1) % 12 + 1, day=15)
    inicio = datetime.combine(
        data_inicio, time(18), tzinfo=config.FUSO
    )
    fim = inicio + timedelta(hours=1)
    limite = inicio.date() + timedelta(days=90)
    evento = {
        "titulo": "Reunião",
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat(),
    }
    criador = simular_criador()
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        criador=criador,
        consultar_llm=simular_llm("criar", evento),
    )

    resposta = supervisor.executar(
        f"Crie uma reunião em {inicio:%d/%m/%Y} das 18h às 19h, {frequencia} "
        f"até {limite:%d/%m/%Y}"
    )

    assert resposta["status"] == "confirmacao"
    regra_gerada = supervisor.evento_pendente["recurrence"][0]
    assert regra_gerada.startswith(regra)
    assert ";UNTIL=" in regra_gerada
    assert f"{resumo}, 18h–19h, até {limite:%d/%m/%Y}" in resposta["mensagem"]
    criador.executar_json.assert_not_called()
    resposta_final = supervisor.executar("sim")
    assert resposta_final["status"] == "sucesso"
    assert criador.executar_json.call_args.args[0]["recurrence"] == [regra_gerada]


def test_recorrencia_nao_reconhecida_pede_esclarecimento_sem_criar():
    evento = evento_teste()
    criador = simular_criador()
    visualizador = simular_visualizador()
    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        criador=criador,
        consultar_llm=simular_llm("criar", evento),
    )

    resposta = supervisor.executar(
        "Crie uma reunião amanhã das 10h às 11h, a cada quinzena"
    )

    assert resposta["status"] == "esclarecimento"
    assert "Não consegui entender a recorrência" in resposta["mensagem"]
    assert supervisor.evento_pendente is None
    visualizador.executar_json.assert_not_called()
    criador.executar_json.assert_not_called()


def test_recorrencia_com_data_final_invalida_pede_esclarecimento():
    visualizador = simular_visualizador()
    criador = simular_criador()
    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        criador=criador,
        consultar_llm=simular_llm("criar", evento_teste()),
    )

    resposta = supervisor.executar(
        "Crie uma reunião amanhã das 10h às 11h todos os dias até 31/02/2027"
    )

    assert resposta["status"] == "esclarecimento"
    assert "data final da recorrência não existe" in resposta["mensagem"]
    assert supervisor.evento_pendente is None
    visualizador.executar_json.assert_not_called()
    criador.executar_json.assert_not_called()


def test_recorrencia_com_duracao_sem_data_exata_pede_esclarecimento():
    visualizador = simular_visualizador()
    criador = simular_criador()
    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        criador=criador,
        consultar_llm=simular_llm("criar", evento_teste()),
    )

    resposta = supervisor.executar(
        "Crie uma reunião amanhã das 10h às 11h toda semana por quatro semanas"
    )

    assert resposta["status"] == "esclarecimento"
    assert "data final específica" in resposta["mensagem"]
    assert supervisor.evento_pendente is None
    visualizador.executar_json.assert_not_called()
    criador.executar_json.assert_not_called()


@pytest.mark.parametrize("hora_inicio", [10, 16])
@pytest.mark.parametrize("modelo_inclui_count", [True, False])
def test_recorrencia_diaria_por_duas_semanas_usa_proxima_data_futura(
    monkeypatch, hora_inicio, modelo_inclui_count
):
    class DataFixa(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 9, 15, 0, tzinfo=tz or config.FUSO)

    monkeypatch.setattr("destrava.agents.supervisor.datetime", DataFixa)
    inicio = datetime(2026, 12, 9, hora_inicio, tzinfo=config.FUSO)
    evento = {
        "titulo": "Futebol",
        "inicio": inicio.isoformat(),
        "fim": (inicio + timedelta(hours=1)).isoformat(),
    }
    if modelo_inclui_count:
        evento["recurrence"] = ["RRULE:FREQ=DAILY;COUNT=14"]
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        criador=simular_criador(),
        consultar_llm=simular_llm("criar", evento),
    )

    resposta = supervisor.executar(
        f"Crie um evento todos os dias por 2 semanas chamado Futebol, "
        f"das {hora_inicio}h às {hora_inicio + 1}h"
    )

    assert resposta["status"] == "confirmacao"
    data_inicio_esperada = date(2026, 12, 10) if hora_inicio <= 15 else date(2026, 12, 9)
    assert datetime.fromisoformat(supervisor.evento_pendente["inicio"]).date() == data_inicio_esperada
    data_final_esperada = data_inicio_esperada + timedelta(days=13)
    ultimo_instante = (
        datetime.combine(data_final_esperada + timedelta(days=1), time.min, tzinfo=config.FUSO)
        - timedelta(seconds=1)
    ).astimezone(timezone.utc)
    assert supervisor.evento_pendente["recurrence"] == [
        f"RRULE:FREQ=DAILY;UNTIL={ultimo_instante:%Y%m%dT%H%M%SZ}"
    ]


# TESTE 6 - Verifica o cancelamento com "não".
def test_confirmacao_nao_cancela():
    evento = evento_teste()
    criador = simular_criador()

    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        criador=criador,
        consultar_llm=simular_llm("criar", evento)
    )

    supervisor.executar(
        "Crie uma reunião amanhã das 10h às 11h"
    )

    resposta = supervisor.executar("não")

    assert resposta["status"] == "cancelado"
    assert supervisor.evento_pendente is None

    criador.executar_json.assert_not_called()


# TESTE 7 - Impede criação em horário ocupado.
def test_horario_ocupado_nao_cria():
    evento = evento_teste()

    visualizador = MagicMock()
    visualizador.executar_json.return_value = {
        "status": "sucesso",
        "dados": {
            "livres": [],
            "total_minutos_livres": 0,
            "ocupados": [{"titulo": "Aula", "tipo": "evento", "inicio": evento["inicio"], "fim": evento["fim"]}],
        }
    }

    criador = simular_criador()

    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        criador=criador,
        consultar_llm=simular_llm("criar", evento)
    )

    resposta = supervisor.executar(
        "Crie uma reunião amanhã das 10h às 11h"
    )

    # Horário ocupado: avisa a sobreposição e espera a decisão, sem criar.
    assert resposta["status"] == "confirmacao"
    assert "se sobrepõe a 'Aula'" in resposta["mensagem"]
    assert supervisor.evento_pendente is not None

    criador.executar_json.assert_not_called()

    assert supervisor.executar("não")["status"] == "cancelado"
    criador.executar_json.assert_not_called()


# TESTE 8 - Verifica JSON inválido da LLM.
def test_json_invalido_nao_consulta_google():
    visualizador = MagicMock()

    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        consultar_llm=lambda prompt: "JSON inválido"
    )

    resposta = supervisor.executar(
        "Quais horários tenho livres amanhã?"
    )

    assert resposta["status"] == "erro"

    visualizador.executar_json.assert_not_called()


# TESTE 9 - Verifica datas inválidas.
def test_datas_invalidas_nao_consultam_google():
    visualizador = MagicMock()

    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        consultar_llm=simular_llm(
            "visualizar",
            {
                "inicio": "data_invalida",
                "fim": "outra_data_invalida"
            }
        )
    )

    resposta = supervisor.executar(
        "Quais horários tenho livres?"
    )

    assert resposta["status"] == "esclarecimento"

    visualizador.executar_json.assert_not_called()


def test_edicao_localiza_evento_e_so_edita_apos_confirmacao():
    evento = evento_teste()
    evento_agenda = {
        "id": "evt-1",
        "titulo": evento["titulo"],
        "inicio": evento["inicio"],
        "fim": evento["fim"],
        "tipo": "evento",
    }
    editor = MagicMock()
    editor.executar_json.return_value = {
        "status": "sucesso",
        "dados": {"evento": {**evento_agenda, "titulo": "Reunião atualizada"}},
    }
    dados = {
        "titulo_evento": "Reunião",
        "data_evento": evento["inicio"][:10],
        "alteracoes": {"titulo": "Reunião atualizada"},
    }
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos([evento_agenda]),
        editor=editor,
        consultar_llm=simular_llm("editar", dados),
    )

    confirmacao = supervisor.executar("Mude a reunião de amanhã para Reunião atualizada")
    assert confirmacao["status"] == "confirmacao"
    editor.executar_json.assert_not_called()

    resposta = supervisor.executar("sim")
    assert resposta["status"] == "sucesso"
    assert resposta["acao"] == "editar"
    editor.executar_json.assert_called_once_with({"id": "evt-1", "titulo": "Reunião atualizada"})


def test_edicao_encaminha_recurrence_apos_confirmacao():
    evento = evento_teste()
    evento_agenda = {
        "id": "evt-recorrente",
        "titulo": evento["titulo"],
        "inicio": evento["inicio"],
        "fim": evento["fim"],
        "tipo": "evento",
    }
    recurrence = ["RRULE:FREQ=WEEKLY;BYDAY=MO"]
    editor = MagicMock()
    editor.executar_json.return_value = {
        "status": "sucesso",
        "dados": {"evento": {**evento_agenda, "recurrence": recurrence}},
    }
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos([evento_agenda]),
        editor=editor,
        consultar_llm=simular_llm(
            "editar",
            {
                "titulo_evento": "Reunião",
                "data_evento": evento["inicio"][:10],
                "alteracoes": {"recurrence": recurrence},
            },
        ),
    )

    confirmacao = supervisor.executar("Torne a reunião semanal")
    assert confirmacao["status"] == "confirmacao"
    assert confirmacao["formulario"]["resumo_recurrence"].startswith("Toda seg")
    resposta = supervisor.executar("sim")

    assert resposta["status"] == "sucesso"
    editor.executar_json.assert_called_once_with(
        {"id": "evt-recorrente", "recurrence": recurrence}
    )


def test_edicao_recorrente_aplica_dias_e_data_final_do_cartao():
    evento = evento_teste()
    inicio = datetime.fromisoformat(evento["inicio"])
    codigo_dia = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")[inicio.weekday()]
    evento_agenda = {
        "id": "evt-recorrente",
        "titulo": evento["titulo"],
        "inicio": evento["inicio"],
        "fim": evento["fim"],
        "tipo": "evento",
    }
    recurrence = [f"RRULE:FREQ=WEEKLY;BYDAY={codigo_dia}"]
    editor = MagicMock()
    editor.executar_json.return_value = {"status": "sucesso", "dados": {"evento": evento_agenda}}
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos([evento_agenda]),
        editor=editor,
        consultar_llm=simular_llm(
            "editar",
            {
                "titulo_evento": "Reunião",
                "data_evento": evento["inicio"][:10],
                "alteracoes": {"recurrence": recurrence},
            },
        ),
    )

    confirmacao = supervisor.executar("Torne a reunião semanal")
    assert confirmacao["formulario"]["recurrence_config"]["weekdays"] == [codigo_dia]
    limite = inicio.date() + timedelta(days=14)
    limite_utc = (
        datetime.combine(limite + timedelta(days=1), time.min, tzinfo=config.FUSO)
        - timedelta(seconds=1)
    ).astimezone(timezone.utc)
    resposta = supervisor._confirmar_operacao_evento(
        True,
        {
            "inicio": inicio.strftime("%Y-%m-%dT%H:%M"),
            "fim": datetime.fromisoformat(evento["fim"]).strftime("%Y-%m-%dT%H:%M"),
            "recurrence_config": {
                "frequency": "WEEKLY",
                "interval": 1,
                "weekdays": [codigo_dia],
                "until": limite.isoformat(),
            },
        },
    )

    assert resposta["status"] == "sucesso"
    enviado = editor.executar_json.call_args.args[0]
    assert enviado["recurrence"] == [
        f"RRULE:FREQ=WEEKLY;BYDAY={codigo_dia};UNTIL={limite_utc:%Y%m%dT%H%M%SZ}"
    ]


def test_edita_varios_eventos_com_confirmacao_individual():
    hoje = datetime.now(config.FUSO).date()
    dias = [hoje + timedelta(days=2), hoje + timedelta(days=3)]
    eventos_agenda = [
        {
            "id": f"evt-{i}",
            "titulo": "Reunião",
            "inicio": datetime.combine(dia, time(10), tzinfo=config.FUSO).isoformat(),
            "fim": datetime.combine(dia, time(11), tzinfo=config.FUSO).isoformat(),
            "tipo": "evento",
        }
        for i, dia in enumerate(dias, start=1)
    ]
    dados = {
        "eventos": [
            {
                "titulo_evento": "Reunião",
                "data_evento": evento["inicio"][:10],
                "alteracoes": {"titulo": "Reunião atualizada"},
            }
            for evento in eventos_agenda
        ]
    }
    editor = MagicMock()
    editor.executar_json.side_effect = [
        {
            "status": "sucesso",
            "dados": {"evento": {**evento, "titulo": "Reunião atualizada"}},
        }
        for evento in eventos_agenda
    ]
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos(eventos_agenda),
        editor=editor,
        consultar_llm=simular_llm("editar", dados),
    )

    confirmacao = supervisor.executar(
        f"Mude as reuniões dos dias {dias[0]:%d/%m} e {dias[1]:%d/%m}"
    )
    assert confirmacao["status"] == "confirmacao"
    assert confirmacao["formulario"]["acao"] == "editar"
    assert confirmacao["formulario"]["evento"]["inicio"] == eventos_agenda[0]["inicio"]
    editor.executar_json.assert_not_called()

    proxima = supervisor.executar("sim")
    assert proxima["status"] == "confirmacao"
    assert proxima["formulario"]["evento"]["inicio"] == eventos_agenda[1]["inicio"]
    assert editor.executar_json.call_count == 1

    resposta = supervisor.executar("sim")
    assert resposta["status"] == "sucesso"
    assert len(resposta["dados"]["eventos"]) == 2
    assert editor.executar_json.call_count == 2


def test_exclusao_cancela_sem_chamar_agente():
    evento = evento_teste()
    evento_agenda = {
        "id": "evt-2",
        "titulo": evento["titulo"],
        "inicio": evento["inicio"],
        "fim": evento["fim"],
        "tipo": "evento",
    }
    excluidor = MagicMock()
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos([evento_agenda]),
        excluidor=excluidor,
        consultar_llm=simular_llm(
            "excluir",
            {"titulo_evento": "Reunião", "data_evento": evento["inicio"][:10]},
        ),
    )

    confirmacao = supervisor.executar("Exclua a reunião de amanhã")
    assert confirmacao["status"] == "confirmacao"
    resposta = supervisor.executar("não")
    assert resposta["status"] == "cancelado"
    excluidor.executar_json.assert_not_called()


def test_exclusao_chama_agente_apos_confirmacao():
    evento = evento_teste()
    evento_agenda = {
        "id": "evt-3",
        "titulo": evento["titulo"],
        "inicio": evento["inicio"],
        "fim": evento["fim"],
        "tipo": "evento",
    }
    excluidor = MagicMock()
    excluidor.executar_json.return_value = {"status": "sucesso"}
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos([evento_agenda]),
        excluidor=excluidor,
        consultar_llm=simular_llm(
            "excluir",
            {"titulo_evento": "Reunião", "data_evento": evento["inicio"][:10]},
        ),
    )

    confirmacao = supervisor.executar("Exclua a reunião de amanhã")
    assert confirmacao["status"] == "confirmacao"
    resposta = supervisor.executar("sim")
    assert resposta["status"] == "sucesso"
    assert resposta["acao"] == "excluir"
    excluidor.executar_json.assert_called_once_with({"id": "evt-3"})


def test_exclui_lote_com_escopo_recorrente_por_botao_e_continua_apos_falha():
    hoje = datetime.now(config.FUSO).date()
    dias = [hoje + timedelta(days=2), hoje + timedelta(days=3)]
    eventos_agenda = [
        {
            "id": "evt-instancia",
            "titulo": "Reunião",
            "inicio": datetime.combine(dias[0], time(10), tzinfo=config.FUSO).isoformat(),
            "fim": datetime.combine(dias[0], time(11), tzinfo=config.FUSO).isoformat(),
            "tipo": "evento",
            "recurring_event_id": "evt-serie",
            "original_start_time": datetime.combine(
                dias[0], time(10), tzinfo=config.FUSO
            ).isoformat(),
        },
        {
            "id": "evt-avulso",
            "titulo": "Consulta",
            "inicio": datetime.combine(dias[1], time(10), tzinfo=config.FUSO).isoformat(),
            "fim": datetime.combine(dias[1], time(11), tzinfo=config.FUSO).isoformat(),
            "tipo": "evento",
        },
    ]
    dados = {
        "eventos": [
            {"titulo_evento": "Reunião", "data_evento": dias[0].isoformat()},
            {"titulo_evento": "Consulta", "data_evento": dias[1].isoformat()},
        ]
    }
    excluidor = MagicMock()
    excluidor.executar_json.side_effect = [
        {"status": "erro", "erro": {"mensagem": "Falha temporária"}},
        {"status": "sucesso"},
    ]
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos(eventos_agenda),
        excluidor=excluidor,
        consultar_llm=simular_llm("excluir", dados),
    )

    escopo = supervisor.executar("Exclua a reunião e a consulta")
    assert escopo["status"] == "esclarecimento"
    assert escopo["quick_replies"] == [
        "Só esta ocorrência",
        "Todas as ocorrências",
        "Esta e as seguintes",
    ]
    excluidor.executar_json.assert_not_called()

    confirmacao = supervisor.executar("Todas as ocorrências")
    assert confirmacao["status"] == "confirmacao"
    assert confirmacao["formulario"]["acao"] == "excluir"
    assert confirmacao["formulario"]["evento"]["inicio"] == eventos_agenda[0]["inicio"]
    assert confirmacao["formulario"]["escopo_exclusao"] == "todas"
    excluidor.executar_json.assert_not_called()

    proxima = supervisor.executar("sim")
    assert proxima["status"] == "confirmacao"
    assert proxima["formulario"]["evento"]["inicio"] == eventos_agenda[1]["inicio"]
    assert excluidor.executar_json.call_count == 1

    resposta = supervisor.executar("sim")
    assert resposta["status"] == "parcial"
    assert len(resposta["dados"]["eventos"]) == 1
    assert len(resposta["dados"]["falhas"]) == 1
    assert excluidor.executar_json.call_args_list[0].args[0] == {
        "id": "evt-serie",
        "escopo": "todas",
    }
    assert excluidor.executar_json.call_args_list[1].args[0] == {
        "id": "evt-avulso",
        "escopo": "ocorrencia",
    }


def test_exclusao_recorrente_pergunta_escopo_com_botoes_e_confirma_depois():
    evento = evento_teste()
    evento_agenda = {
        "id": "evt-instancia",
        "titulo": evento["titulo"],
        "inicio": evento["inicio"],
        "fim": evento["fim"],
        "tipo": "evento",
        "recurring_event_id": "evt-serie",
        "original_start_time": evento["inicio"],
    }
    excluidor = MagicMock()
    excluidor.executar_json.return_value = {"status": "sucesso"}
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos([evento_agenda]),
        excluidor=excluidor,
        consultar_llm=simular_llm(
            "excluir",
            {"titulo_evento": "Reunião", "data_evento": evento["inicio"][:10]},
        ),
    )

    esclarecimento = supervisor.executar("Exclua a reunião de amanhã")
    assert esclarecimento["status"] == "esclarecimento"
    assert esclarecimento["quick_replies"] == [
        "Só esta ocorrência",
        "Todas as ocorrências",
        "Esta e as seguintes",
    ]
    excluidor.executar_json.assert_not_called()

    confirmacao = supervisor.executar("Esta e as seguintes")
    assert confirmacao["status"] == "confirmacao"
    assert "esta ocorrência e todas as seguintes" in confirmacao["mensagem"]
    excluidor.executar_json.assert_not_called()

    resposta = supervisor.executar("sim")
    assert resposta["status"] == "sucesso"
    excluidor.executar_json.assert_called_once_with(
        {
            "id": "evt-serie",
            "escopo": "esta_e_seguintes",
            "inicio_original": evento["inicio"],
        }
    )


def test_esclarecimento_de_exclusao_nao_pergunta_o_escopo():
    pergunta = (
        "Para excluir o evento 'Teste', por favor, informe a data exata de início "
        "(mês e ano), o horário do evento e qual escopo de exclusão você deseja "
        "('ocorrencia', 'todas' ou 'esta_e_seguintes')."
    )
    supervisor = AgenteSupervisor(
        consultar_llm=simular_llm("esclarecer", pergunta=pergunta),
    )

    resposta = supervisor.executar("Exclua o evento 'Teste'")

    assert resposta["status"] == "esclarecimento"
    assert "data exata de início" in resposta["mensagem"]
    assert "horário do evento" in resposta["mensagem"]
    assert "escopo" not in resposta["mensagem"].lower()
    assert "Envie um novo pedido completo." in resposta["mensagem"]


@pytest.mark.parametrize(
    ("escopo", "id_esperado", "pedido"),
    [
        ("ocorrencia", "evt-instancia", "Exclua somente esta ocorrência da reunião de amanhã"),
        ("todas", "evt-serie", "Exclua todas as ocorrências da reunião de amanhã"),
    ],
)
def test_exclusao_recorrente_encaminha_o_escopo_escolhido(escopo, id_esperado, pedido):
    evento = evento_teste()
    evento_agenda = {
        "id": "evt-instancia",
        "titulo": evento["titulo"],
        "inicio": evento["inicio"],
        "fim": evento["fim"],
        "tipo": "evento",
        "recurring_event_id": "evt-serie",
        "original_start_time": evento["inicio"],
    }
    excluidor = MagicMock()
    excluidor.executar_json.return_value = {"status": "sucesso"}
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos([evento_agenda]),
        excluidor=excluidor,
        consultar_llm=simular_llm(
            "excluir",
            {
                "titulo_evento": "Reunião",
                "data_evento": evento["inicio"][:10],
                "escopo_exclusao": escopo,
            },
        ),
    )

    confirmacao = supervisor.executar(pedido)
    assert confirmacao["status"] == "confirmacao"
    supervisor.executar("sim")
    excluidor.executar_json.assert_called_once_with(
        {"id": id_esperado, "escopo": escopo}
    )


def test_eventos_ambiguos_pedem_horario_sem_escrever_na_agenda():
    evento = evento_teste()
    inicio_segundo = datetime.fromisoformat(evento["inicio"]) + timedelta(hours=2)
    fim_segundo = datetime.fromisoformat(evento["fim"]) + timedelta(hours=2)
    eventos = [
        {
            "id": "evt-1",
            "titulo": evento["titulo"],
            "inicio": evento["inicio"],
            "fim": evento["fim"],
            "tipo": "evento",
        },
        {
            "id": "evt-2",
            "titulo": evento["titulo"],
            "inicio": inicio_segundo.isoformat(),
            "fim": fim_segundo.isoformat(),
            "tipo": "evento",
        },
    ]
    excluidor = MagicMock()
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos(eventos),
        excluidor=excluidor,
        consultar_llm=simular_llm(
            "excluir",
            {"titulo_evento": "Reunião", "data_evento": evento["inicio"][:10]},
        ),
    )

    resposta = supervisor.executar("Exclua a reunião de amanhã")
    assert resposta["status"] == "esclarecimento"
    assert "horário de início" in resposta["mensagem"]
    excluidor.executar_json.assert_not_called()


def test_edicao_de_eventos_com_mesmo_titulo_e_horario_inicio_encaminha_ao_painel():
    evento = evento_teste()
    eventos = [
        {
            "id": "evt-1",
            "titulo": evento["titulo"],
            "inicio": evento["inicio"],
            "fim": evento["fim"],
            "tipo": "evento",
        },
        {
            "id": "evt-2",
            "titulo": evento["titulo"],
            "inicio": evento["inicio"],
            "fim": evento["fim"],
            "tipo": "evento",
        },
    ]
    editor = MagicMock()
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos(eventos),
        editor=editor,
        consultar_llm=simular_llm(
            "editar",
            {
                "titulo_evento": "Reunião",
                "data_evento": evento["inicio"][:10],
                "hora_evento": "10:00",
                "alteracoes": {"titulo": "Reunião atualizada"},
            },
        ),
    )

    resposta = supervisor.executar("Edite as reuniões de amanhã às 10h")

    assert resposta["status"] == "indisponivel"
    assert resposta["acao"] == "editar"
    assert resposta["encerrar_conversa"] is True
    assert "agente não é capaz" in resposta["mensagem"].lower()
    assert "painel" in resposta["mensagem"].lower()
    assert supervisor.operacao_pendente is None
    editor.executar_json.assert_not_called()


def test_exclusao_de_eventos_com_mesmo_titulo_e_horario_inicio_encaminha_ao_painel():
    evento = evento_teste()
    eventos = [
        {
            "id": "evt-1",
            "titulo": evento["titulo"],
            "inicio": evento["inicio"],
            "fim": evento["fim"],
            "tipo": "evento",
        },
        {
            "id": "evt-2",
            "titulo": evento["titulo"],
            "inicio": evento["inicio"],
            "fim": evento["fim"],
            "tipo": "evento",
        },
    ]
    excluidor = MagicMock()
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos(eventos),
        excluidor=excluidor,
        consultar_llm=simular_llm(
            "excluir",
            {
                "titulo_evento": "Reunião",
                "data_evento": evento["inicio"][:10],
                "hora_evento": "10:00",
            },
        ),
    )

    resposta = supervisor.executar("Exclua as reuniões de amanhã às 10h")

    assert resposta["status"] == "indisponivel"
    assert resposta["acao"] == "excluir"
    assert resposta["encerrar_conversa"] is True
    assert "agente não é capaz de excluir" in resposta["mensagem"].lower()
    assert "painel" in resposta["mensagem"].lower()
    assert supervisor.operacao_pendente is None
    excluidor.executar_json.assert_not_called()


def test_horario_do_evento_desambigua_a_exclusao():
    evento = evento_teste()
    inicio_segundo = datetime.fromisoformat(evento["inicio"]) + timedelta(hours=2)
    fim_segundo = datetime.fromisoformat(evento["fim"]) + timedelta(hours=2)
    eventos = [
        {
            "id": "evt-1",
            "titulo": evento["titulo"],
            "inicio": evento["inicio"],
            "fim": evento["fim"],
            "tipo": "evento",
        },
        {
            "id": "evt-2",
            "titulo": evento["titulo"],
            "inicio": inicio_segundo.isoformat(),
            "fim": fim_segundo.isoformat(),
            "tipo": "evento",
        },
    ]
    excluidor = MagicMock()
    excluidor.executar_json.return_value = {"status": "sucesso"}
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos(eventos),
        excluidor=excluidor,
        consultar_llm=simular_llm(
            "excluir",
            {
                "titulo_evento": "Reunião",
                "data_evento": evento["inicio"][:10],
                "hora_evento": inicio_segundo.strftime("%H:%M"),
            },
        ),
    )

    confirmacao = supervisor.executar("Exclua a reunião de amanhã das 12h")
    assert confirmacao["status"] == "confirmacao"
    resposta = supervisor.executar("sim")
    assert resposta["status"] == "sucesso"
    excluidor.executar_json.assert_called_once_with({"id": "evt-2"})


# ------------------------------------------------- LLM é a única interpretação


def _dados(dia_offset, h1, h2, data_texto=None):
    dia = datetime.now(config.FUSO).date() + timedelta(days=dia_offset)
    ini = data_texto or datetime.combine(dia, time(h1), tzinfo=config.FUSO).isoformat()
    fim = data_texto or datetime.combine(dia, time(h2), tzinfo=config.FUSO).isoformat()
    return {"titulo": "Futebol", "inicio": ini, "fim": fim}


def _supervisor(llm, visualizador=None, criador=None):
    chamadas = MagicMock(side_effect=llm)
    sup = AgenteSupervisor(
        visualizador=visualizador or simular_visualizador(),
        criador=criador or simular_criador(),
        consultar_llm=chamadas,
    )
    return sup, chamadas


def test_a_criar_valido_pede_confirmacao():
    sup, llm = _supervisor(simular_llm("criar", _dados(1, 17, 19)))
    r = sup.executar("Crie futebol amanhã das 5 da tarde até as 7 da noite")
    assert r["status"] == "confirmacao"
    assert "Responda 'sim' ou 'não'" in r["mensagem"]


def test_b_esclarecer_chama_a_llm():
    sup, llm = _supervisor(simular_llm("esclarecer", pergunta="Informe os horários."))
    r = sup.executar("Crie uma reunião amanhã")
    assert r["status"] == "esclarecimento"
    llm.assert_called_once()


def test_c_data_inexistente_da_llm():
    dados = _dados(1, 0, 0, data_texto="2027-02-31T14:00:00")
    sup, _ = _supervisor(simular_llm("criar", dados))
    r = sup.executar("Crie uma reunião em 31/02/2027 das 14h às 15h")
    assert r["status"] == "esclarecimento"
    assert "Não entendi o título, o dia ou os horários" in r["mensagem"]
    assert r["pedido"] == "criar"


def test_d_criar_no_passado():
    sup, _ = _supervisor(simular_llm("criar", _dados(-1, 10, 11)))
    r = sup.executar("Crie uma reunião ontem das 10h às 11h")
    assert r["status"] == "esclarecimento"


def test_e_criar_durante_o_sono():
    sup, _ = _supervisor(simular_llm("criar", _dados(1, 2, 4)))
    r = sup.executar("Crie uma reunião amanhã das 2h às 4h")
    assert r["status"] == "erro"
    assert "sono" in r["mensagem"]


def test_f_criar_em_horario_ocupado_avisa_a_sobreposicao_e_deixa_decidir():
    dados = _dados(1, 17, 19)
    treino = {"titulo": "Treino", "tipo": "evento", "inicio": dados["inicio"], "fim": dados["fim"]}
    visualizador = MagicMock()
    visualizador.executar_json.return_value = {
        "status": "sucesso", "dados": {"livres": [], "total_minutos_livres": 0, "ocupados": [treino]}}
    criador = simular_criador()
    sup, _ = _supervisor(simular_llm("criar", dados), visualizador=visualizador, criador=criador)
    r = sup.executar("Crie futebol amanhã das 17h às 19h")
    assert r["status"] == "confirmacao"
    assert "se sobrepõe a 'Treino'" in r["mensagem"]
    assert r["formulario"]["sobreposicoes"] == [{k: treino[k] for k in ("titulo", "inicio", "fim")}]
    # A pessoa viu o aviso e decidiu agendar mesmo assim.
    assert sup.executar("sim")["status"] == "sucesso"
    criador.executar_json.assert_called_once()


def test_g_confirmacao_sim_nao_e_outra_resposta():
    dados = _dados(1, 17, 19)
    criador = simular_criador()
    sup, _ = _supervisor(simular_llm("criar", dados), criador=criador)
    sup.executar("Crie futebol amanhã das 17h às 19h")
    assert "sim" in sup.executar("talvez")["mensagem"]
    assert sup.evento_pendente is not None
    assert sup.executar("sim")["status"] == "sucesso"
    criador.executar_json.assert_called_once()

    sup, _ = _supervisor(simular_llm("criar", dados), criador=criador)
    sup.executar("Crie futebol amanhã das 17h às 19h")
    assert sup.executar("não")["status"] == "cancelado"


def test_h_visualizar_continua_funcionando():
    dia = datetime.now(config.FUSO).date() + timedelta(days=1)
    dados = {"inicio": datetime.combine(dia, time.min, tzinfo=config.FUSO).isoformat(),
             "fim": datetime.combine(dia + timedelta(days=1), time.min, tzinfo=config.FUSO).isoformat()}
    sup, _ = _supervisor(simular_llm("visualizar", dados))
    r = sup.executar("Quais meus horários livres amanhã?")
    assert r["status"] == "sucesso" and r["acao"] == "visualizar"


def test_i_sem_validacao_por_regex_de_criacao():
    import inspect
    from destrava.agents import supervisor
    codigo = inspect.getsource(supervisor)
    for resto in ("crie|criar", "_horarios_do_pedido", "_conferir_texto"):
        assert resto not in codigo
    assert "quer_criar" not in codigo


# ------------------------------- "sim"/"não" do cronograma não usa a LLM


def _supervisor_com_cronograma():
    llm = MagicMock()
    sup = AgenteSupervisor(visualizador=simular_visualizador(), criador=simular_criador(), consultar_llm=llm)
    sup.cronograma_pendente = [_dados(1, 8, 9)]
    return sup, llm


def test_cronograma_nao_cancela_sem_llm():
    sup, llm = _supervisor_com_cronograma()
    r = sup.executar("não")
    assert r["status"] == "cancelado" and sup.cronograma_pendente is None
    llm.assert_not_called()


def test_cronograma_resposta_estranha_pede_sim_ou_nao():
    sup, llm = _supervisor_com_cronograma()
    r = sup.executar("talvez")
    assert r["status"] == "confirmacao" and sup.cronograma_pendente is not None
    llm.assert_not_called()


def test_cronograma_sim_cria_sem_llm():
    sup, llm = _supervisor_com_cronograma()
    r = sup.executar("sim")
    assert r["acao"] == "planejar" and sup.cronograma_pendente is None
    llm.assert_not_called()


def test_visualizar_eventos_inclui_os_horarios_fixos_do_destrava(monkeypatch):
    evento = evento_teste()
    inicio = datetime.fromisoformat(evento["inicio"]).replace(hour=0, minute=0)
    fim = inicio + timedelta(days=1)
    monkeypatch.setattr(config, "HORARIOS_FIXOS", [
        {"nome": "Aula", "dias": [inicio.weekday()], "inicio": "19:00", "fim": "22:30"},
        {"nome": "Outro dia", "dias": [(inicio.weekday() + 3) % 7], "inicio": "08:00", "fim": "09:00"},
    ])
    visualizador = MagicMock()
    visualizador.executar_json.return_value = {
        "status": "sucesso",
        "dados": {"livres": [], "total_minutos_livres": 0, "ocupados": [
            {"id": "e1", "titulo": "Reunião", "inicio": evento["inicio"],
             "fim": evento["fim"], "tipo": "evento"},
        ]},
    }
    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        consultar_llm=simular_llm(
            "visualizar",
            {"inicio": inicio.isoformat(), "fim": fim.isoformat(), "tipo": "eventos"},
        ),
    )

    resposta = supervisor.executar("O que tenho agendado amanhã?")

    linhas = resposta["mensagem"].splitlines()
    assert any("Reunião" in linha for linha in linhas)
    assert f"- Aula (horário fixo): {inicio:%d/%m/%Y}, das 19:00 às 22:30" in linhas
    assert "Outro dia" not in resposta["mensagem"]
    assert [e["id"] for e in resposta["dados"]["eventos"]] == ["e1"]
    assert resposta["dados"]["horarios_fixos"][0]["titulo"] == "Aula"


def test_visualizar_so_com_horario_fixo_nao_diz_que_esta_vazio(monkeypatch):
    amanha = datetime.now(config.FUSO).date() + timedelta(days=1)
    inicio = datetime.combine(amanha, time(0), tzinfo=config.FUSO)
    monkeypatch.setattr(config, "HORARIOS_FIXOS", [
        {"nome": "Trabalho", "dias": [inicio.weekday()], "inicio": "08:00", "fim": "12:00"},
    ])
    visualizador = MagicMock()
    visualizador.executar_json.return_value = {
        "status": "sucesso",
        "dados": {"livres": [], "total_minutos_livres": 0, "ocupados": []},
    }
    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        consultar_llm=simular_llm(
            "visualizar",
            {"inicio": inicio.isoformat(), "fim": (inicio + timedelta(days=1)).isoformat(),
             "tipo": "eventos"},
        ),
    )

    resposta = supervisor.executar("O que tenho amanhã?")

    assert "Não encontrei" not in resposta["mensagem"]
    assert "Trabalho (horário fixo)" in resposta["mensagem"]


def _ocorrencia_recorrente():
    evento = evento_teste()
    return {
        "id": "evt-instancia",
        "titulo": evento["titulo"],
        "inicio": evento["inicio"],
        "fim": evento["fim"],
        "tipo": "evento",
        "recurring_event_id": "evt-serie",
        "original_start_time": evento["inicio"],
    }


@pytest.mark.parametrize(
    "botao, esperado",
    [
        ("Só esta ocorrência", {"id": "evt-instancia", "escopo": "ocorrencia"}),
        ("Todas as ocorrências", {"id": "evt-serie", "escopo": "todas"}),
        ("Esta e as seguintes", {"id": "evt-serie", "escopo": "esta_e_seguintes"}),
    ],
)
def test_edicao_recorrente_pergunta_o_mesmo_escopo_da_exclusao(botao, esperado):
    ocorrencia = _ocorrencia_recorrente()
    novo_inicio = datetime.fromisoformat(ocorrencia["inicio"]) + timedelta(hours=4)
    alteracoes = {"inicio": novo_inicio.isoformat(),
                  "fim": (novo_inicio + timedelta(hours=1)).isoformat()}
    editor = MagicMock()
    editor.executar_json.return_value = {
        "status": "sucesso", "dados": {"evento": {"id": esperado["id"], "titulo": "Reunião"}},
    }
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos([ocorrencia]),
        editor=editor,
        consultar_llm=simular_llm("editar", {
            "titulo_evento": "Reunião", "data_evento": ocorrencia["inicio"][:10],
            "alteracoes": alteracoes,
        }),
    )

    pergunta = supervisor.executar("Mude a reunião de amanhã para as 14h")
    assert pergunta["status"] == "esclarecimento"
    assert pergunta["quick_replies"] == ["Só esta ocorrência", "Todas as ocorrências", "Esta e as seguintes"]
    assert "editar" in pergunta["mensagem"]
    editor.executar_json.assert_not_called()

    confirmacao = supervisor.executar(botao)
    assert confirmacao["status"] == "confirmacao"
    assert confirmacao["formulario"]["escopo_edicao"] == esperado["escopo"]

    resposta = supervisor.executar("sim")
    assert resposta["status"] == "sucesso"
    entrada = editor.executar_json.call_args.args[0]
    assert {"id": entrada["id"], "escopo": entrada["escopo"]} == esperado
    assert datetime.fromisoformat(entrada["inicio"]) == novo_inicio
    if esperado["escopo"] != "ocorrencia":
        assert datetime.fromisoformat(entrada["inicio_ocorrencia"]) == datetime.fromisoformat(ocorrencia["inicio"])
    if esperado["escopo"] == "esta_e_seguintes":
        assert entrada["inicio_original"] == ocorrencia["original_start_time"]


def test_edicao_recorrente_com_escopo_no_texto_nao_pergunta():
    ocorrencia = _ocorrencia_recorrente()
    editor = MagicMock()
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos([ocorrencia]),
        editor=editor,
        consultar_llm=simular_llm("editar", {
            "titulo_evento": "Reunião", "data_evento": ocorrencia["inicio"][:10],
            "alteracoes": {"titulo": "Daily"},
        }),
    )

    resposta = supervisor.executar("Renomeie todas as ocorrências da reunião para Daily")

    assert resposta["status"] == "confirmacao"
    assert resposta["formulario"]["escopo_edicao"] == "todas"


def test_mudar_a_regra_so_desta_ocorrencia_pede_escopo_da_serie():
    ocorrencia = _ocorrencia_recorrente()
    supervisor = AgenteSupervisor(
        visualizador=simular_eventos([ocorrencia]),
        editor=MagicMock(),
        consultar_llm=simular_llm("editar", {
            "titulo_evento": "Reunião", "data_evento": ocorrencia["inicio"][:10],
            "alteracoes": {"recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=FR"]},
        }),
    )

    supervisor.executar("Mude a reunião para toda sexta")
    resposta = supervisor.executar("Só esta ocorrência")

    assert resposta["status"] == "esclarecimento"
    assert resposta["quick_replies"] == ["Todas as ocorrências", "Esta e as seguintes"]
    confirmacao = supervisor.executar("Todas as ocorrências")
    assert confirmacao["status"] == "confirmacao"
    assert confirmacao["formulario"]["escopo_edicao"] == "todas"


def _plantoes(dias_com_evento, dias_pedidos):
    eventos_agenda = [
        {
            "id": f"plantao-{dia:%d}",
            "titulo": "Plantão",
            "inicio": datetime.combine(dia, time(10), tzinfo=config.FUSO).isoformat(),
            "fim": datetime.combine(dia, time(11), tzinfo=config.FUSO).isoformat(),
            "tipo": "evento",
        }
        for dia in dias_com_evento
    ]
    pedido = {"eventos": [
        {"titulo_evento": "Plantão", "data_evento": dia.isoformat()} for dia in dias_pedidos
    ]}
    return eventos_agenda, pedido


def _visualizador_por_dia(eventos):
    """Devolve só os eventos do dia consultado, como o Google faria."""
    visualizador = MagicMock()

    def consultar(entrada, **_):
        dia = entrada["inicio"][:10]
        return {"status": "sucesso",
                "dados": {"ocupados": [e for e in eventos if e["inicio"][:10] == dia]}}

    visualizador.executar_json.side_effect = consultar
    return visualizador


def test_exclusao_em_massa_segue_com_os_encontrados_e_avisa_o_que_faltou():
    hoje = datetime.now(config.FUSO).date()
    d1, d2, d3 = (hoje + timedelta(days=n) for n in (2, 3, 4))
    eventos_agenda, pedido = _plantoes([d1, d3], [d1, d2, d3])
    excluidor = MagicMock()
    excluidor.executar_json.side_effect = lambda entrada: {
        "status": "sucesso", "dados": {"evento": {"id": entrada["id"], "titulo": "Plantão"}},
    }
    supervisor = AgenteSupervisor(
        visualizador=_visualizador_por_dia(eventos_agenda),
        excluidor=excluidor,
        consultar_llm=simular_llm("excluir", pedido),
    )

    primeiro = supervisor.executar("Apague os plantões")
    assert primeiro["status"] == "confirmacao"
    assert primeiro["formulario"]["lote"] == {"atual": 1, "total": 2}
    assert primeiro["formulario"]["nao_encontrados"] == [
        {"titulo": "Plantão", "quando": f"{d2:%d/%m}", "motivo": "não encontrado nessa data"},
    ]
    excluidor.executar_json.assert_not_called()

    segundo = supervisor._confirmar_lote(True)
    assert segundo["status"] == "confirmacao"
    assert segundo["formulario"]["lote"] == {"atual": 2, "total": 2}
    assert "nao_encontrados" not in segundo["formulario"]

    final = supervisor._confirmar_lote(True)
    assert final["status"] == "parcial"
    assert [c.args[0]["id"] for c in excluidor.executar_json.call_args_list] == [
        f"plantao-{d1:%d}", f"plantao-{d3:%d}",
    ]
    assert final["mensagem"].startswith("2 de 3 eventos excluídos.")
    assert f"Não encontrei: Plantão ({d2:%d/%m}): não encontrado nessa data." in final["mensagem"]


def test_edicao_em_massa_sem_nenhum_encontrado_nao_abre_cartao():
    hoje = datetime.now(config.FUSO).date()
    d1, d2 = hoje + timedelta(days=2), hoje + timedelta(days=3)
    _, pedido = _plantoes([], [d1, d2])
    for item in pedido["eventos"]:
        item["alteracoes"] = {"local": "Sala 3"}
    editor = MagicMock()
    supervisor = AgenteSupervisor(
        visualizador=_visualizador_por_dia([]),
        editor=editor,
        consultar_llm=simular_llm("editar", pedido),
    )

    resposta = supervisor.executar("Coloque os plantões na Sala 3")

    assert resposta["status"] == "esclarecimento"
    assert "Não encontrei nenhum dos eventos para editar" in resposta["mensagem"]
    assert supervisor.lote_pendente is None
    editor.executar_json.assert_not_called()


def test_lote_com_agenda_indisponivel_nao_faz_nada():
    hoje = datetime.now(config.FUSO).date()
    _, pedido = _plantoes([], [hoje + timedelta(days=2)])
    visualizador = MagicMock()
    visualizador.executar_json.side_effect = RuntimeError("503")
    supervisor = AgenteSupervisor(
        visualizador=visualizador, excluidor=MagicMock(),
        consultar_llm=simular_llm("excluir", {"eventos": pedido["eventos"] * 2}),
    )

    resposta = supervisor.executar("Apague os plantões")

    assert resposta["status"] == "erro"
    assert supervisor.lote_pendente is None


def _supervisor_criando(evento):
    criador = simular_criador()
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        criador=criador,
        consultar_llm=simular_llm("criar", evento),
    )
    return supervisor


def test_recorrencia_mensal_sem_data_inicial_comeca_no_proximo_dia_pedido():
    hoje = datetime.now(config.FUSO).date()
    alvo = hoje + timedelta(days=5)
    limite = hoje + timedelta(days=120)
    inicio = datetime.combine(alvo, time(9), tzinfo=config.FUSO)
    supervisor = _supervisor_criando({
        "titulo": "Pagar contas",
        "inicio": inicio.isoformat(),
        "fim": (inicio + timedelta(hours=1)).isoformat(),
        "recurrence": [f"RRULE:FREQ=MONTHLY;BYMONTHDAY={alvo.day}"],
    })

    resposta = supervisor.executar(
        f"Crie pagar contas todo dia {alvo.day} do mês das 9h às 10h até {limite:%d/%m/%Y}"
    )

    assert resposta["status"] == "confirmacao", resposta["mensagem"]
    assert datetime.fromisoformat(resposta["formulario"]["inicio"]).date() == alvo


def test_recorrencia_mensal_sem_dia_na_regra_mantem_o_dia_do_modelo():
    hoje = datetime.now(config.FUSO).date()
    alvo = hoje + timedelta(days=5)
    inicio = datetime.combine(alvo, time(9), tzinfo=config.FUSO)
    supervisor = _supervisor_criando({
        "titulo": "Pagar contas",
        "inicio": inicio.isoformat(),
        "fim": (inicio + timedelta(hours=1)).isoformat(),
        "recurrence": ["RRULE:FREQ=MONTHLY"],
    })

    resposta = supervisor.executar(
        f"Crie pagar contas todo mês das 9h às 10h até {hoje + timedelta(days=120):%d/%m/%Y}"
    )

    assert resposta["status"] == "confirmacao", resposta["mensagem"]
    assert datetime.fromisoformat(resposta["formulario"]["inicio"]).date() == alvo


def test_recorrencia_semanal_com_horario_de_hoje_ja_passado_comeca_na_proxima_semana(monkeypatch):
    hoje = datetime.now(config.FUSO).date()

    class DataFixa(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.combine(hoje, time(23, 0), tzinfo=tz or config.FUSO)

    monkeypatch.setattr("destrava.agents.supervisor.datetime", DataFixa)
    codigo = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"][hoje.weekday()]
    inicio = datetime.combine(hoje, time(6), tzinfo=config.FUSO)
    supervisor = _supervisor_criando({
        "titulo": "Corrida",
        "inicio": inicio.isoformat(),
        "fim": (inicio + timedelta(hours=1)).isoformat(),
        "recurrence": [f"RRULE:FREQ=WEEKLY;BYDAY={codigo}"],
    })

    resposta = supervisor.executar(
        f"Crie corrida toda semana neste dia das 6h às 7h até {hoje + timedelta(days=60):%d/%m/%Y}"
    )

    assert resposta["status"] == "confirmacao", resposta["mensagem"]
    assert datetime.fromisoformat(resposta["formulario"]["inicio"]).date() == hoje + timedelta(days=7)


def test_regra_da_llm_com_duracao_sem_data_final_pede_a_data():
    hoje = datetime.now(config.FUSO).date()
    terca = hoje + timedelta(days=(1 - hoje.weekday()) % 7 or 7)
    inicio = datetime.combine(terca, time(6), tzinfo=config.FUSO)
    criador = simular_criador()
    supervisor = AgenteSupervisor(
        visualizador=simular_visualizador(),
        criador=criador,
        consultar_llm=simular_llm("criar", {
            "titulo": "Corrida",
            "inicio": inicio.isoformat(),
            "fim": (inicio + timedelta(hours=1)).isoformat(),
            "recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=TU"],
        }),
    )

    resposta = supervisor.executar("Crie corrida toda terça das 6h às 7h por 3 semanas")

    assert resposta["status"] == "esclarecimento"
    assert "data final específica" in resposta["mensagem"]
    criador.executar_json.assert_not_called()
