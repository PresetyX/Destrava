"""Testes da rota POST /chat/stream com um Supervisor falso (sem Ollama nem Google)."""

import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from destrava.agents.supervisor import AgenteSupervisor
from destrava.core import config
from backend.chat import ValoresCartao, _supervisor, router


class SupervisorFalso:
    def __init__(self, resposta: dict | Exception):
        self.resposta = resposta
        self.pedidos: list[str] = []

    def executar(self, pedido: str) -> dict:
        self.pedidos.append(pedido)
        if isinstance(self.resposta, Exception):
            raise self.resposta
        return self.resposta


def _cliente(supervisor: SupervisorFalso) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.state.supervisor = supervisor
    return TestClient(app)


def _conversar(cliente: TestClient, *mensagens: tuple[str, str]) -> list[dict]:
    resposta = cliente.post("/chat/stream", json={
        "modelo": "gemma-2b",
        "sistema": "regras",
        "mensagens": [{"papel": p, "conteudo": c} for p, c in mensagens],
    })
    assert resposta.status_code == 200
    assert resposta.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(linha) for linha in resposta.text.splitlines() if linha.strip()]


def _confirmar(
    cliente: TestClient,
    confirmado: bool = True,
    valores: dict | None = None,
) -> list[dict]:
    corpo = {"confirmado": confirmado}
    if valores is not None:
        corpo["valores"] = valores
    resposta = cliente.post("/chat/confirmar", json=corpo)
    assert resposta.status_code == 200
    assert resposta.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(linha) for linha in resposta.text.splitlines() if linha.strip()]


def _texto(linhas: list[dict]) -> str:
    return "".join(linha["valor"] for linha in linhas if linha["tipo"] == "token")


def test_valores_cartao_aceitam_configuracao_de_recorrencia():
    valores = ValoresCartao.model_validate({
        "inicio": "2026-12-12T10:00",
        "fim": "2026-12-12T11:00",
        "recurrence_config": {
            "frequency": "WEEKLY",
            "interval": 1,
            "weekdays": ["SA", "SU"],
            "until": "2027-01-30",
        },
    })

    assert valores.model_dump(mode="json", exclude_none=True) == {
        "inicio": "2026-12-12T10:00",
        "fim": "2026-12-12T11:00",
        "recurrence_config": {
            "frequency": "WEEKLY",
            "interval": 1,
            "weekdays": ["SA", "SU"],
            "until": "2027-01-30",
        },
    }


def test_envia_ultima_mensagem_do_usuario_e_devolve_o_texto():
    supervisor = SupervisorFalso({"status": "confirmacao", "acao": "criar",
                                  "mensagem": "Confirma a criação? Responda 'sim' ou 'não'."})
    linhas = _conversar(_cliente(supervisor),
                        ("usuario", "oi"), ("assistente", "Olá!"), ("usuario", "Crie X amanhã das 13h às 14h"))

    assert supervisor.pedidos == ["Crie X amanhã das 13h às 14h"]
    assert linhas[0]["tipo"] == "status"
    # Quem responde são os botões: a frase que pedia para digitar sai do texto.
    assert _texto(linhas) == "Confirma a criação?"
    assert {"tipo": "pedir_confirmacao"} in linhas
    assert not any(linha["tipo"] == "acao_agenda" for linha in linhas)


def test_evento_criado_vira_acao_agenda():
    evento = {"id": "abc", "titulo": "Reunião", "inicio": "2026-11-18T13:00:00-03:00",
              "fim": "2026-11-18T14:00:00-03:00", "link": "https://calendar.google.com/x"}
    linhas = _conversar(_cliente(SupervisorFalso(
        {"status": "sucesso", "acao": "criar", "mensagem": "Evento 'Reunião' criado com sucesso!", "dados": evento}
    )), ("usuario", "sim"))

    acoes = [linha for linha in linhas if linha["tipo"] == "acao_agenda"]
    assert acoes == [{"tipo": "acao_agenda", "acao": "created", "evento": evento}]


def test_eventos_criados_em_lote_viram_uma_acao_por_evento():
    eventos = [
        {"id": "evt-1", "titulo": "Teste", "inicio": "a", "fim": "b"},
        {"id": "evt-2", "titulo": "Teste", "inicio": "c", "fim": "d"},
    ]
    linhas = _conversar(
        _cliente(
            SupervisorFalso(
                {
                    "status": "sucesso",
                    "acao": "criar",
                    "mensagem": "2 eventos criados.",
                    "dados": {"eventos": eventos, "falhas": []},
                }
            )
        ),
        ("usuario", "Crie dois eventos"),
    )

    assert [
        linha for linha in linhas if linha["tipo"] == "acao_agenda"
    ] == [
        {"tipo": "acao_agenda", "acao": "created", "evento": evento}
        for evento in eventos
    ]


def test_confirmacao_do_chat_executa_lote_pendente(monkeypatch):
    hoje = datetime.now(config.FUSO).date()
    datas = [hoje + timedelta(days=2), hoje + timedelta(days=3)]
    eventos = [
        {
            "titulo": "Teste",
            "inicio": datetime.combine(dia, datetime.min.time(), tzinfo=config.FUSO)
            .replace(hour=10)
            .isoformat(),
            "fim": datetime.combine(dia, datetime.min.time(), tzinfo=config.FUSO)
            .replace(hour=11)
            .isoformat(),
        }
        for dia in datas
    ]
    visualizador = MagicMock()
    visualizador.executar_json.side_effect = lambda entrada, **kwargs: {
        "status": "sucesso",
        "dados": {
            "livres": [{
                "inicio": entrada["inicio"],
                "fim": entrada["fim"],
                "duracao_minutos": 60,
            }]
        },
    }
    criador = MagicMock()
    criador.executar_json.side_effect = [
        {
            "status": "sucesso",
            "dados": {"evento": {"id": f"evt-{i}", **evento}},
        }
        for i, evento in enumerate(eventos, start=1)
    ]
    supervisor = AgenteSupervisor(visualizador=visualizador, criador=criador)
    monkeypatch.setattr(
        "backend.chat.perguntar",
        lambda *args, **kwargs: json.dumps({
            "acao": "criar",
            "dados": {"eventos": eventos},
        }),
    )
    cliente = _cliente(supervisor)

    previa = _conversar(
        cliente,
        ("usuario", f"Crie Teste em {datas[0]:%d/%m} e {datas[1]:%d/%m}, das 10h às 11h"),
    )
    primeira_forma = next(
        linha["formulario"] for linha in previa if linha["tipo"] == "pedir_formulario"
    )
    assert primeira_forma["acao"] == "criar"
    assert primeira_forma["inicio"] == eventos[0]["inicio"]
    criador.executar_json.assert_not_called()

    inicio_corrigido = datetime.combine(
        datas[0], datetime.min.time(), tzinfo=config.FUSO
    ).replace(hour=11).isoformat()
    fim_corrigido = datetime.combine(
        datas[0], datetime.min.time(), tzinfo=config.FUSO
    ).replace(hour=12).isoformat()
    proxima = _confirmar(
        cliente, valores={"inicio": inicio_corrigido, "fim": fim_corrigido}
    )
    assert not [linha for linha in proxima if linha["tipo"] == "acao_agenda"]
    segunda_forma = next(
        linha["formulario"] for linha in proxima if linha["tipo"] == "pedir_formulario"
    )
    assert segunda_forma["inicio"] == eventos[1]["inicio"]
    assert criador.executar_json.call_count == 1

    linhas = _confirmar(cliente)
    assert len([linha for linha in linhas if linha["tipo"] == "acao_agenda"]) == 2
    assert criador.executar_json.call_count == 2


def test_esclarecimento_emite_respostas_rapidas_para_botoes():
    opcoes = ["Só esta ocorrência", "Todas as ocorrências", "Esta e as seguintes"]
    linhas = _conversar(
        _cliente(
            SupervisorFalso(
                {
                    "status": "esclarecimento",
                    "acao": "esclarecer",
                    "mensagem": "Qual escopo deseja excluir?",
                    "quick_replies": opcoes,
                }
            )
        ),
        ("usuario", "Exclua a reunião recorrente"),
    )

    assert {"tipo": "quick_replies", "opcoes": opcoes} in linhas


def test_cronograma_parcial_envia_os_eventos_que_foram_criados():
    criados = [{"id": "1", "titulo": "A", "inicio": "x", "fim": "y"},
               {"id": "2", "titulo": "B", "inicio": "x", "fim": "y"}]
    linhas = _conversar(_cliente(SupervisorFalso(
        {"status": "parcial", "acao": "planejar", "mensagem": "Parcial.", "dados": {"eventos_criados": criados}}
    )), ("usuario", "sim"))

    assert [linha["evento"]["id"] for linha in linhas if linha["tipo"] == "acao_agenda"] == ["1", "2"]


def test_funcao_indisponivel_sugere_painel_manual():
    linhas = _conversar(_cliente(SupervisorFalso(
        {"status": "indisponivel", "acao": "editar", "mensagem": "Ainda não."}
    )), ("usuario", "mude minha reunião"))
    assert linhas[-1] == {"tipo": "sugerir_painel_manual"}


def test_edicao_indisponivel_encerra_conversa_e_sugere_painel_manual():
    linhas = _conversar(_cliente(SupervisorFalso({
        "status": "indisponivel",
        "acao": "editar",
        "encerrar_conversa": True,
        "mensagem": "Edite pelo painel.",
    })), ("usuario", "edite os eventos"))

    assert {"tipo": "sugerir_painel_manual"} in linhas
    assert linhas[-1] == {"tipo": "fim_conversa"}


def test_planejar_responde_como_o_planejador_e_pede_o_projeto():
    from destrava.agents.planejador import MENSAGEM_NAO_ENTENDI

    linhas = _conversar(_cliente(SupervisorFalso(
        {"status": "indisponivel", "acao": "planejar", "mensagem": "Posso ajudar com a agenda."}
    )), ("usuario", "planeje"))
    assert _texto(linhas) == MENSAGEM_NAO_ENTENDI
    assert linhas[-1] == {"tipo": "pedir_projeto"}
    assert {"tipo": "sugerir_painel_manual"} not in linhas


def test_fora_do_escopo_fica_no_supervisor():
    from destrava.agents.supervisor import AgenteSupervisor

    mensagem = AgenteSupervisor._indisponivel("fora_escopo")["mensagem"]
    linhas = _conversar(_cliente(SupervisorFalso(
        {"status": "indisponivel", "acao": "fora_escopo", "mensagem": mensagem}
    )), ("usuario", "Me chamo leonardo"))
    assert _texto(linhas) == mensagem
    assert mensagem.startswith("Não entendi.")
    assert {"tipo": "pedir_projeto"} not in linhas
    assert {"tipo": "sugerir_painel_manual"} not in linhas


def test_excecao_no_supervisor_vira_mensagem_e_nao_derruba_o_stream():
    linhas = _conversar(_cliente(SupervisorFalso(RuntimeError("Ollama fora do ar"))), ("usuario", "oi"))
    assert "Ollama fora do ar" in _texto(linhas)


def test_sem_mensagens_e_rejeitado():
    resposta = _cliente(SupervisorFalso({})).post("/chat/stream", json={"mensagens": []})
    assert resposta.status_code == 422


def test_cada_modelo_do_seletor_vai_para_a_sua_tag_do_ollama(monkeypatch):
    from backend import chat

    usados: list[str | None] = []
    monkeypatch.setattr(chat, "perguntar", lambda prompt, formato=None, modelo=None: usados.append(modelo))

    class SupervisorQueConsulta(SupervisorFalso):
        def executar(self, pedido):
            self.consultar_llm("prompt")
            return {"status": "sucesso", "acao": "visualizar", "mensagem": "ok"}

    cliente = _cliente(SupervisorQueConsulta({}))
    for id_frontend in ("gemma-2b", "gemma-4-26b-a4b-q4_0", "gemma-4-12b-sfp8"):
        cliente.post("/chat/stream", json={"modelo": id_frontend, "mensagens": [{"papel": "usuario", "conteudo": "x"}]})

    assert usados == [chat.config.MODELOS_CHAT[i] for i in ("gemma-2b", "gemma-4-26b-a4b-q4_0", "gemma-4-12b-sfp8")]
    assert len(set(usados)) == 3


def test_evento_criado_ou_cancelado_encerra_a_conversa():
    for resposta in (
        {"status": "sucesso", "acao": "criar", "mensagem": "Criado!", "dados": {"id": "e1", "titulo": "X", "inicio": "2026-11-20T10:00:00-03:00", "fim": "2026-11-20T11:00:00-03:00"}},
        {"status": "cancelado", "acao": "criar", "mensagem": "Criação cancelada."},
    ):
        linhas = _conversar(_cliente(SupervisorFalso(resposta)), ("usuario", "sim"))
        assert linhas[-1] == {"tipo": "fim_conversa"}


def test_edicao_e_exclusao_emitem_acao_e_encerram_conversa():
    evento = {
        "id": "evt-1",
        "titulo": "Reunião",
        "inicio": "2026-11-18T13:00:00-03:00",
        "fim": "2026-11-18T14:00:00-03:00",
    }
    for acao, tipo in (("editar", "updated"), ("excluir", "deleted")):
        linhas = _conversar(_cliente(SupervisorFalso({
            "status": "sucesso",
            "acao": acao,
            "mensagem": "Concluído.",
            "dados": {"evento": evento},
        })), ("usuario", "sim"))

        assert {"tipo": "acao_agenda", "acao": tipo, "evento": evento} in linhas
        assert linhas[-1] == {"tipo": "fim_conversa"}


def test_rota_chat_stream_encaminha_as_quatro_operacoes(monkeypatch):
    amanha = datetime.now(config.FUSO).date() + timedelta(days=1)
    inicio = datetime.combine(amanha, datetime.min.time(), tzinfo=config.FUSO)
    inicio_evento = inicio.replace(hour=10)
    fim_evento = inicio_evento + timedelta(hours=1)
    evento_existente = {
        "id": "evt-10",
        "titulo": "Reunião",
        "inicio": inicio_evento.isoformat(),
        "fim": fim_evento.isoformat(),
        "tipo": "evento",
    }

    visualizador = type("VisualizadorFalso", (), {})()

    def visualizar(entrada, incluir_ocupados=False):
        if incluir_ocupados:
            return {"status": "sucesso", "dados": {"ocupados": [evento_existente]}}
        return {
            "status": "sucesso",
            "dados": {
                "livres": [{"inicio": entrada["inicio"], "fim": entrada["fim"], "duracao_minutos": 60}],
                "total_minutos_livres": 60,
            },
        }

    visualizador.executar_json = visualizar
    criador, editor, excluidor = MagicMock(), MagicMock(), MagicMock()
    criador.executar_json.return_value = {
        "status": "sucesso",
        "dados": {"evento": {"id": "evt-new", "titulo": "Estudo", "inicio": inicio_evento.isoformat(),
                             "fim": fim_evento.isoformat()}},
    }
    editor.executar_json.return_value = {
        "status": "sucesso",
        "dados": {"evento": {**evento_existente, "local": "Biblioteca"}},
    }
    excluidor.executar_json.return_value = {"status": "sucesso"}
    supervisor = AgenteSupervisor(
        visualizador=visualizador,
        criador=criador,
        editor=editor,
        excluidor=excluidor,
    )

    interpretacoes = iter([
        {"acao": "visualizar", "dados": {"inicio": inicio.isoformat(),
                                          "fim": (inicio + timedelta(days=1)).isoformat()}},
        {"acao": "criar", "dados": {"titulo": "Estudo", "inicio": inicio_evento.isoformat(),
                                     "fim": fim_evento.isoformat()}},
        {"acao": "editar", "dados": {"titulo_evento": "Reunião", "data_evento": amanha.isoformat(),
                                      "hora_evento": "10:00", "alteracoes": {"local": "Biblioteca"}}},
        {"acao": "excluir", "dados": {"titulo_evento": "Reunião", "data_evento": amanha.isoformat(),
                                       "hora_evento": "10:00"}},
    ])
    monkeypatch.setattr(
        "backend.chat.perguntar",
        lambda prompt, formato=None, modelo=None: json.dumps(next(interpretacoes)),
    )

    # Supervisor já criado (como no main.py), sem o cartão ligado: o chat liga.
    assert supervisor.confirmar_visualizacao is False
    cliente = _cliente(supervisor)

    previa_vista = _conversar(cliente, ("usuario", "Quais horários estão livres amanhã?"))
    assert supervisor.confirmar_visualizacao is True
    assert _texto(previa_vista).startswith("Vou verificar na sua agenda **quais horários estão livres**")
    assert "Ainda não consultei" in _texto(previa_vista)
    assert next(l for l in previa_vista if l["tipo"] == "pedir_formulario")["formulario"]["acao"] == "visualizar"
    vista = _confirmar(cliente)
    assert "livres" in _texto(vista)

    previa_criacao = _conversar(cliente, ("usuario", "Crie estudo amanhã das 10h às 11h"))
    assert _texto(previa_criacao).startswith("Vou criar **Estudo**")
    cartao = next(linha for linha in previa_criacao if linha["tipo"] == "pedir_formulario")["formulario"]
    assert cartao["acao"] == "criar" and cartao["inicio"] == inicio_evento.isoformat()
    criada = _confirmar(cliente)
    assert {"tipo": "acao_agenda", "acao": "created",
            "evento": criador.executar_json.return_value["dados"]["evento"]} in criada

    busca_edicao = _conversar(cliente, ("usuario", "Mude a reunião de amanhã para a Biblioteca"))
    assert _texto(busca_edicao).startswith("Para editar, primeiro preciso encontrar o evento **Reunião**")
    previa_edicao = _confirmar(cliente)
    assert _texto(previa_edicao).startswith("Vou editar **Reunião**")
    editada = _confirmar(cliente)
    assert {"tipo": "acao_agenda", "acao": "updated",
            "evento": editor.executar_json.return_value["dados"]["evento"]} in editada

    busca_exclusao = _conversar(cliente, ("usuario", "Exclua a reunião de amanhã"))
    assert _texto(busca_exclusao).startswith("Para excluir, primeiro preciso encontrar o evento **Reunião**")
    previa_exclusao = _confirmar(cliente)
    assert _texto(previa_exclusao).startswith("Vou excluir **Reunião**")
    excluida = _confirmar(cliente)
    acao_exclusao = next(linha for linha in excluida if linha.get("acao") == "deleted")
    assert acao_exclusao["evento"]["id"] == evento_existente["id"]
    assert acao_exclusao["evento"]["titulo"] == evento_existente["titulo"]
    assert criador.executar_json.call_count == editor.executar_json.call_count == excluidor.executar_json.call_count == 1


def test_main_monta_rota_chat_stream():
    from backend.main import app

    assert "/chat/stream" in app.openapi()["paths"]


def test_rota_reusa_os_agentes_inicializados_pelo_backend():
    app = FastAPI()
    app.state.visualizador = MagicMock()
    app.state.planejador = MagicMock()
    request = Request({"type": "http", "app": app})

    supervisor = _supervisor(request)

    assert supervisor.visualizador is app.state.visualizador
    assert supervisor.planejador is app.state.planejador


def test_pergunta_pendente_nao_encerra_a_conversa():
    for resposta in (
        {"status": "confirmacao", "acao": "criar", "mensagem": "Confirma?"},
        {"status": "sucesso", "acao": "visualizar", "mensagem": "Você tem 2h livres."},
    ):
        linhas = _conversar(_cliente(SupervisorFalso(resposta)), ("usuario", "x"))
        assert {"tipo": "fim_conversa"} not in linhas


def test_falha_encerra_a_conversa_e_pede_um_novo_pedido_completo():
    """O Supervisor não continua o pedido que falhou: a próxima mensagem começa do zero."""
    for resposta in (
        {"status": "esclarecimento", "acao": "esclarecer", "mensagem": "Qual horário?"},
        {"status": "erro", "acao": "criar", "mensagem": "Não consegui consultar sua agenda."},
    ):
        linhas = _conversar(_cliente(SupervisorFalso(resposta)), ("usuario", "x"))
        assert {"tipo": "fim_conversa"} in linhas
        assert "envie um novo pedido completo, em uma única mensagem" in _texto(linhas)


def test_reiniciar_esquece_as_confirmacoes_pendentes():
    supervisor = SupervisorFalso({"status": "sucesso", "acao": "visualizar", "mensagem": "ok"})
    supervisor.evento_pendente = {"titulo": "Reunião"}
    supervisor.cronograma_pendente = [{"titulo": "Etapa 1"}]
    resposta = _cliente(supervisor).post("/chat/reiniciar")
    assert resposta.status_code == 204
    assert supervisor.evento_pendente is None and supervisor.cronograma_pendente is None


def test_texto_do_cartao_de_edicao_diz_o_escopo():
    from backend.chat import texto_do_cartao

    texto = texto_do_cartao({"acao": "editar", "evento": {"titulo": "Aula"}, "escopo_edicao": "todas"})

    assert texto.startswith("Vou editar todas as ocorrências da série de **Aula**")


def test_pergunta_de_escopo_com_botoes_nao_pede_novo_pedido():
    linhas = _conversar(
        _cliente(SupervisorFalso({
            "status": "esclarecimento", "acao": "esclarecer",
            "mensagem": "'Inglês' faz parte de uma série recorrente. Quais ocorrências você quer editar?",
            "quick_replies": ["Só esta ocorrência", "Todas as ocorrências", "Esta e as seguintes"],
        })),
        ("usuario", "Mude o inglês de quinta"),
    )

    assert "novo pedido" not in _texto(linhas)
    assert {"tipo": "fim_conversa"} not in linhas


def test_primeiro_cartao_do_lote_avisa_quem_nao_foi_encontrado():
    from backend.chat import texto_do_cartao

    texto = texto_do_cartao({
        "acao": "excluir", "evento": {"titulo": "Plantão"},
        "lote": {"atual": 1, "total": 2},
        "nao_encontrados": [{"titulo": "Plantão", "quando": "15/12", "motivo": "não encontrado nessa data"}],
    })

    assert texto.startswith("Não consegui encontrar:\n- Plantão (15/12): não encontrado nessa data")
    assert "Sigo com os que encontrei, um de cada vez." in texto
    assert "**Evento 1 de 2.** Vou excluir" in texto


def test_evento_excluido_pelo_chat_sai_do_banco_local(monkeypatch):
    import backend.chat as chat

    removidos = []
    monkeypatch.setattr(chat, "remover_eventos", removidos.extend)
    linhas = _conversar(
        _cliente(SupervisorFalso({
            "status": "parcial", "acao": "excluir", "mensagem": "2 de 3 eventos excluídos.",
            "dados": {"eventos": [{"id": "s1", "titulo": "Plantão"}, {"id": "s2", "titulo": "Plantão"}]},
        })),
        ("usuario", "Apague os plantões"),
    )

    assert [l["acao"] for l in linhas if l["tipo"] == "acao_agenda"] == ["deleted", "deleted"]
    assert removidos == ["s1", "s2"]
