"""POST /projetos lê o prazo do texto, e POST /prazos/interpretar lê uma resposta curta."""

import csv
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import backend.main as main
from destrava.core import config


@pytest.fixture(autouse=True)
def dataset_story_points_temporario(tmp_path, monkeypatch):
    caminho_dataset = tmp_path / "global_dataset.csv"
    monkeypatch.setattr(main, "CAMINHO_DATASET_STORY_POINTS", caminho_dataset)
    return caminho_dataset


class PlanejadorQueGuardaOPrazo:
    def __init__(self):
        self.prazos = []

    def executar(self, texto, prazo):
        self.prazos.append(prazo)
        return {"tarefas": [{"etapa": 1, "titulo": "Cadastro", "objetivo": "o", "entregaveis": "e",
                             "demonstracao": "d", "dependencia": 0, "story_points": 3}]}


class EstimadorFalso:
    def prever_lote(self, tarefas):
        return [5 for _ in tarefas]


def _cliente():
    planejador = PlanejadorQueGuardaOPrazo()
    main.app.state.planejador = planejador
    main.app.state.story_points_predictor = EstimadorFalso()
    return TestClient(main.app), planejador


def _hoje():
    return datetime.now(config.FUSO).date()


def test_prazo_no_proprio_texto():
    cliente, planejador = _cliente()
    resposta = cliente.post("/projetos", json={"texto": "Quero um app de receitas, tenho uma semana"}).json()
    esperado = (_hoje() + timedelta(weeks=1)).isoformat()
    assert resposta["prazo"] == esperado
    assert planejador.prazos == [esperado]
    assert "precisa_prazo" not in resposta


def test_prazo_explicito_tem_prioridade():
    cliente, planejador = _cliente()
    resposta = cliente.post("/projetos", json={"texto": "app até amanhã", "prazo": "2099-01-01"}).json()
    assert resposta["prazo"] == "2099-01-01"


def test_sem_prazo_planeja_e_pede_o_prazo():
    cliente, planejador = _cliente()
    resposta = cliente.post("/projetos", json={"texto": "Quero um app de receitas"}).json()
    assert resposta["prazo"] is None
    assert resposta["precisa_prazo"] is True
    assert len(resposta["tarefas"]) == 1
    assert planejador.prazos == [(_hoje() + timedelta(days=30)).isoformat()]


def test_prazo_que_ja_passou_da_422():
    cliente, _ = _cliente()
    resposta = cliente.post("/projetos", json={"texto": "app até 2020-01-01"})
    assert resposta.status_code == 422
    assert "já passou" in resposta.json()["detail"]


def test_adiciona_ao_dataset_somente_tarefas_com_story_points_alterados(
    dataset_story_points_temporario,
):
    dataset_story_points_temporario.write_text(
        "text,storypoints\nExistente,2\n",
        encoding="utf-8",
    )
    tarefas = [
        {
            "etapa": 1,
            "titulo": "Cadastro",
            "objetivo": "Permitir criar contas",
            "entregaveis": "Endpoint de cadastro",
            "demonstracao": "Criar uma conta e entrar",
            "dependencia": 0,
            "story_points": 3,
        },
        {
            "etapa": 2,
            "titulo": "Perfil",
            "objetivo": "Exibir dados da conta",
            "entregaveis": "Tela de perfil",
            "demonstracao": "Visualizar dados cadastrados",
            "dependencia": 1,
            "story_points": 8,
        },
    ]

    class PlanejadorComTarefas:
        def executar(self, texto, prazo):
            return {"tarefas": tarefas}

    class EstimadorMisto:
        def prever_lote(self, tarefas):
            return [5, 8]

    main.app.state.planejador = PlanejadorComTarefas()
    main.app.state.story_points_predictor = EstimadorMisto()
    cliente = TestClient(main.app)

    resposta = cliente.post(
        "/projetos",
        json={"texto": "Projeto", "prazo": "2099-01-01"},
    )

    assert resposta.status_code == 200
    with dataset_story_points_temporario.open(
        newline="", encoding="utf-8"
    ) as arquivo:
        linhas = list(csv.DictReader(arquivo))
    assert linhas == [
        {"text": "Existente", "storypoints": "2"},
        {
            "text": (
                "Cadastro. Permitir criar contas. Endpoint de cadastro. "
                "Criar uma conta e entrar"
            ),
            "storypoints": "5",
        }
    ]


def test_nao_cria_dataset_quando_story_points_nao_mudam(
    dataset_story_points_temporario,
):
    cliente, _ = _cliente()

    class EstimadorSemAlteracoes:
        def prever_lote(self, tarefas):
            return [tarefa["story_points"] for tarefa in tarefas]

    main.app.state.story_points_predictor = EstimadorSemAlteracoes()

    resposta = cliente.post(
        "/projetos",
        json={"texto": "Projeto", "prazo": "2099-01-01"},
    )

    assert resposta.status_code == 200
    assert not dataset_story_points_temporario.exists()


def test_interpretar_prazo():
    cliente, _ = _cliente()
    assert cliente.post("/prazos/interpretar", json={"texto": "até amanhã"}).json() == {
        "prazo": (_hoje() + timedelta(days=1)).isoformat()
    }
    assert cliente.post("/prazos/interpretar", json={"texto": "não sei"}).json() == {"prazo": None}
    assert cliente.post("/prazos/interpretar", json={"texto": "até 31/02"}).status_code == 422


# ---------------------------------------------------------------------------
# Prazo confirmado no formulário (o frontend sempre manda "prazo")
# ---------------------------------------------------------------------------


def test_planejador_recebe_o_prazo_confirmado_mesmo_com_outra_data_no_texto():
    # O texto fala em "amanhã", mas o usuário corrigiu no calendário: vale o campo.
    cliente, planejador = _cliente()
    confirmado = (_hoje() + timedelta(days=20)).isoformat()

    resposta = cliente.post("/projetos", json={"texto": "app até amanhã", "prazo": confirmado}).json()

    assert resposta["prazo"] == confirmado
    assert planejador.prazos == [confirmado]


def test_prazo_confirmado_hoje_e_aceito():
    cliente, planejador = _cliente()
    hoje = _hoje().isoformat()
    assert cliente.post("/projetos", json={"texto": "app", "prazo": hoje}).status_code == 200
    assert planejador.prazos == [hoje]


def test_prazo_confirmado_no_passado_da_422_e_nao_chama_o_planejador():
    cliente, planejador = _cliente()
    ontem = (_hoje() - timedelta(days=1)).isoformat()

    resposta = cliente.post("/projetos", json={"texto": "app", "prazo": ontem})

    assert resposta.status_code == 422
    assert "já passou" in resposta.json()["detail"]
    assert planejador.prazos == []


def test_prazo_confirmado_fora_do_formato_da_422():
    cliente, planejador = _cliente()
    resposta = cliente.post("/projetos", json={"texto": "app", "prazo": "20/12/2099"})
    assert resposta.status_code == 422
    assert "AAAA-MM-DD" in resposta.json()["detail"]
    assert planejador.prazos == []
