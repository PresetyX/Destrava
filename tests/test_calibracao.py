from types import SimpleNamespace
import pytest
from fastapi import HTTPException

import backend.main as main
from backend.main import (
    ProjetoRequest,
    criar_projeto,
    listar_perguntas_calibracao,
    registrar_respostas_calibracao,
    story_points_perguntas,
)


@pytest.fixture(autouse=True)
def dataset_story_points_temporario(tmp_path, monkeypatch):
    monkeypatch.setattr(
        main,
        "CAMINHO_DATASET_STORY_POINTS",
        tmp_path / "global_dataset.csv",
    )


def test_listar_perguntas_calibracao_devolve_lista_no_contrato():
    resposta = listar_perguntas_calibracao()

    assert len(resposta["perguntas"]) == len(story_points_perguntas)
    assert isinstance(resposta["perguntas"], list)


def test_registrar_respostas_calibracao_devolve_apenas_status():
    respostas = story_points_perguntas.copy()

    resposta = registrar_respostas_calibracao(respostas)

    assert resposta == {"status": "sucesso"}


def _criar_projeto_com_2_story_points():

    class PlanejadorFalso:
        def executar(self, texto, prazo):
            return {
                "tarefas": [
                    {
                        "etapa": 1,
                        "titulo": "Tarefa",
                        "objetivo": "Objetivo",
                        "entregaveis": "Entrega",
                        "demonstracao": "Demonstração",
                        "story_points": 3,
                    }
                ]
            }

    class PredictorFalso:
        # O backend pede as estimativas do plano inteiro de uma vez.
        def prever_lote(self, tarefas):
            return [2 for _ in tarefas]

    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                planejador=PlanejadorFalso(),
                story_points_predictor=PredictorFalso(),
            )
        )
    )
    resposta = criar_projeto(
        ProjetoRequest(texto="Projeto", prazo="2099-12-01"),
        request,
    )

    return resposta["tarefas"][0]["tempo_estimado_minutos"]


def test_sem_calibracao_cada_story_point_vale_60_minutos():
    # 2 story points x MINUTOS_POR_STORY_POINT (60, pomodoro.py).
    assert _criar_projeto_com_2_story_points() == 120


def test_calibracao_define_os_minutos_de_cada_story_point():
    registrar_respostas_calibracao([15 * pontos for pontos in story_points_perguntas])

    assert _criar_projeto_com_2_story_points() == 30


def test_nao_sei_usa_o_padrao_do_dataset():
    # 3 respostas a 45 min/SP; as outras 7 em "Não sei" valem SP x 60 min.
    respostas = [None, *[45 * pontos for pontos in story_points_perguntas[1:4]], *[None] * 6]
    minutos = sum(r if r is not None else 60 * p for r, p in zip(respostas, story_points_perguntas))
    por_ponto = round(minutos / sum(story_points_perguntas))  # 3285 / 59 = 55,7 -> 56

    assert registrar_respostas_calibracao(respostas) == {"status": "sucesso"}
    assert _criar_projeto_com_2_story_points() == 2 * por_ponto == 112


def test_calibracao_sem_nenhuma_resposta_usa_o_padrao():
    # Sem mínimo: tudo "Não sei" conclui a calibração com 60 min por story point.
    assert registrar_respostas_calibracao([None] * len(story_points_perguntas)) == {"status": "sucesso"}
    assert _criar_projeto_com_2_story_points() == 120


def test_uma_resposta_basta():
    respostas = [None] * len(story_points_perguntas)
    respostas[0] = 30 * story_points_perguntas[0]  # 30 min/SP numa tarefa de 3 SP

    assert registrar_respostas_calibracao(respostas) == {"status": "sucesso"}
    assert _criar_projeto_com_2_story_points() < 120


@pytest.mark.parametrize(
    "respostas, mensagem",
    [
        (story_points_perguntas[:-1], "número de respostas"),
        ([*story_points_perguntas[:-1], 0], "maiores que zero"),
    ],
)
def test_registrar_respostas_calibracao_rejeita_entrada_invalida(
    respostas: list[int], mensagem: str
):
    with pytest.raises(HTTPException, match=mensagem):
        registrar_respostas_calibracao(respostas)
