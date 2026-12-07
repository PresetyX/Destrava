"""POST /projetos/etapas/replanejar: refaz uma etapa e estima os story points de novo."""

from fastapi.testclient import TestClient

import backend.main as main
from destrava.agents.planejador import ErroPlanejador

TAREFAS = [
    {"etapa": 1, "titulo": "Cadastro", "objetivo": "o", "entregaveis": "e", "demonstracao": "d",
     "dependencias": [], "story_points": 3},
    {"etapa": 2, "titulo": "Listagem", "objetivo": "o", "entregaveis": "e", "demonstracao": "d",
     "dependencias": [1], "story_points": 2},
]


class PlanejadorFalso:
    def __init__(self, erro=None):
        self.erro = erro
        self.chamadas = []

    def refazer_etapa(self, projeto, prazo, tarefas, etapa, feedback, modelo=None):
        self.chamadas.append((projeto, prazo, etapa, feedback, modelo))
        if self.erro:
            raise self.erro
        return {"etapa": etapa, "titulo": "Paciente vê a lista", "objetivo": "o", "entregaveis": "e",
                "demonstracao": "d", "story_points": 1, "dependencias": [1]}


class EstimadorFalso:
    def prever_lote(self, tarefas):
        return [8 for _ in tarefas]


def _cliente(planejador):
    main.app.state.planejador = planejador
    main.app.state.story_points_predictor = EstimadorFalso()
    return TestClient(main.app)


def _corpo(**outros):
    corpo = {"texto": "App de consultas", "prazo": "2099-01-01", "tarefas": TAREFAS,
             "etapa": 2, "feedback": "o título está genérico"}
    corpo.update(outros)
    return corpo


def test_devolve_a_etapa_nova_com_story_points_da_rede_neural():
    planejador = PlanejadorFalso()
    resposta = _cliente(planejador).post("/projetos/etapas/replanejar", json=_corpo())

    assert resposta.status_code == 200
    tarefa = resposta.json()["tarefa"]
    assert tarefa["titulo"] == "Paciente vê a lista"
    assert tarefa["story_points"] == 8
    assert tarefa["tempo_estimado_minutos"] > 0
    assert planejador.chamadas == [("App de consultas", "2099-01-01", 2, "o título está genérico", None)]


def test_feedback_vazio_e_recusado():
    resposta = _cliente(PlanejadorFalso()).post("/projetos/etapas/replanejar", json=_corpo(feedback="  "))
    assert resposta.status_code == 422


def test_erros_do_planejador_viram_status_http():
    casos = [(ValueError("A etapa 7 não existe no plano."), 422),
             (ErroPlanejador("fora do contrato", "{}"), 502),
             (RuntimeError("Ollama fora do ar"), 503)]
    for erro, status in casos:
        resposta = _cliente(PlanejadorFalso(erro)).post("/projetos/etapas/replanejar", json=_corpo())
        assert resposta.status_code == status
