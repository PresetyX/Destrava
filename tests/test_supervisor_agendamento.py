"""Testes de agendamento de 60 min sem Google nem Ollama."""
from datetime import datetime, timedelta
from unittest.mock import MagicMock

from destrava.agents.supervisor import AgenteSupervisor
from destrava.core import config


def montar_supervisor(tarefas=3):
    inicio = datetime.now(config.FUSO).replace(hour=14, minute=0, second=0, microsecond=0) + timedelta(days=1)
    fim = inicio + timedelta(hours=6)

    agente_criar = MagicMock()
    agente_criar.executar_json.side_effect = lambda evento: {
        "status": "sucesso",
        "dados": {"evento": {"id": evento["titulo"], **evento}},
        "fluxo": {"fim": {"detalhe": {"periodo_confere": True}}},
    }

    supervisor = AgenteSupervisor(
        visualizador=MagicMock(),
        criador=agente_criar,
        planejador=MagicMock(),
    )
    supervisor.consultar_periodos_projeto = MagicMock(return_value={
        "status": "sucesso",
        "dados": {
            "tarefas": [
                {"etapa": i, "titulo": f"Tarefa {i}"}
                for i in range(tarefas)
            ],
            "livres": [{"inicio": inicio.isoformat(), "fim": fim.isoformat()}],
        },
    })
    supervisor.verificar_disponibilidade = MagicMock(return_value=True)
    return supervisor, agente_criar


def test_previa_nao_cria_eventos():
    supervisor, criador = montar_supervisor()
    resposta = supervisor.preparar_agendamento("2026-12-20")
    assert resposta["status"] == "confirmacao"
    assert len(resposta["dados"]["eventos"]) == 3
    assert all(evento["titulo"].startswith("[Destrava]") for evento in resposta["dados"]["eventos"])
    criador.executar_json.assert_not_called()


def test_duracao_fixa_de_60_minutos():
    supervisor, _ = montar_supervisor()
    eventos = supervisor.preparar_agendamento("2026-12-20")["dados"]["eventos"]
    duracoes = [
        round((datetime.fromisoformat(e["fim"]) - datetime.fromisoformat(e["inicio"])).total_seconds() / 60)
        for e in eventos
    ]
    assert duracoes == [70, 70, 70]


def test_sim_cria_uma_unica_vez():
    supervisor, criador = montar_supervisor()
    supervisor.preparar_agendamento("2026-12-20")
    resposta = supervisor.confirmar_agendamento(True)
    assert resposta["status"] == "sucesso"
    assert criador.executar_json.call_count == 3
    assert supervisor.confirmar_agendamento(True)["status"] == "erro"
    assert criador.executar_json.call_count == 3


def test_nao_cancela_sem_criar():
    supervisor, criador = montar_supervisor()
    supervisor.preparar_agendamento("2026-12-20")
    assert supervisor.confirmar_agendamento(False)["status"] == "cancelado"
    criador.executar_json.assert_not_called()


def test_conflito_bloqueia_todo_agendamento():
    supervisor, criador = montar_supervisor()
    supervisor.preparar_agendamento("2026-12-20")
    supervisor.verificar_disponibilidade.return_value = False
    assert supervisor.confirmar_agendamento(True)["status"] == "erro"
    criador.executar_json.assert_not_called()


def test_sem_espaco_nao_cria():
    supervisor, criador = montar_supervisor(tarefas=5)
    assert supervisor.preparar_agendamento("2026-12-20")["status"] == "erro"
    criador.executar_json.assert_not_called()


def test_erro_apos_um_evento_informa_criacao_parcial():
    supervisor, criador = montar_supervisor()
    chamado = 0

    def criar(evento):
        nonlocal chamado
        chamado += 1
        if chamado == 2:
            return {"status": "erro", "erro": {"mensagem": "Falha simulada"}}
        return {"status": "sucesso", "dados": {"evento": {"id": "1", **evento}}}

    criador.executar_json.side_effect = criar
    supervisor.preparar_agendamento("2026-12-20")
    resposta = supervisor.confirmar_agendamento(True)
    assert resposta["status"] == "parcial"
    assert len(resposta["dados"]["eventos_criados"]) == 1




def test_todas_as_sessoes_do_plano_levam_o_mesmo_projeto():
    supervisor, criador = montar_supervisor()
    supervisor.preparar_agendamento("2026-12-20")

    resposta = supervisor.confirmar_agendamento(True)

    projeto_id = resposta["dados"]["projeto_id"]
    assert projeto_id
    enviados = [chamada.args[0]["projeto_id"] for chamada in criador.executar_json.call_args_list]
    assert enviados == [projeto_id] * 3
    assert {evento["projeto_id"] for evento in resposta["dados"]["eventos_criados"]} == {projeto_id}


def test_cada_plano_agendado_tem_projeto_proprio():
    primeiro, _ = montar_supervisor()
    primeiro.preparar_agendamento("2026-12-20")
    segundo, _ = montar_supervisor()
    segundo.preparar_agendamento("2026-12-20")

    assert (primeiro.confirmar_agendamento(True)["dados"]["projeto_id"]
            != segundo.confirmar_agendamento(True)["dados"]["projeto_id"])
