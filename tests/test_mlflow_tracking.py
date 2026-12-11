import csv

import mlflow
import numpy as np
import pytest

from mlops.tracking import (
    calcular_metricas_story_points,
    configurar_mlflow,
    registrar_metricas_etapa,
)


def _runs_mlflow(tmp_path, monkeypatch):
    uri_banco = (tmp_path / "tracking.db").as_posix()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{uri_banco}")
    mlflow.set_tracking_uri(f"sqlite:///{uri_banco}")
    return mlflow


def test_conclusao_registra_previsto_real_e_erros(tmp_path, monkeypatch):
    tracker = _runs_mlflow(tmp_path, monkeypatch)
    from backend import calendario

    monkeypatch.setattr(calendario, "buscar_storypoints_evento", lambda _id: 4)
    monkeypatch.setattr(calendario.pomodoro, "MINUTOS_POR_STORY_POINT", 60)

    calendario._registrar_monitoramento_etapa("evento", minutos=360, fracao=1.0)

    experimento = tracker.get_experiment_by_name("monitoramento")
    runs = tracker.tracking.MlflowClient().search_runs([experimento.experiment_id])
    assert len(runs) == 1
    assert runs[0].data.metrics == pytest.approx({
        "previsto": 4.0,
        "real": 6.0,
        "erro": 2.0,
        "erro_assinado": 2.0,
        "dentro_1_sp": 0.0,
        "mdae_sp": 2.0,
        "msle": np.square(np.log1p(6) - np.log1p(4)),
        "erro_percentual": 200 / 6,
    })


def test_conclusao_sem_previsao_ainda_registra_valor_real(tmp_path, monkeypatch):
    tracker = _runs_mlflow(tmp_path, monkeypatch)

    registrar_metricas_etapa(story_points_previstos=None, story_points_reais=3)

    experimento = tracker.get_experiment_by_name("monitoramento")
    runs = tracker.tracking.MlflowClient().search_runs([experimento.experiment_id])
    assert len(runs) == 1
    assert runs[0].data.metrics == {"real": 3.0}


def test_configurar_mlflow_restaura_experimento_excluido(tmp_path, monkeypatch):
    tracker = _runs_mlflow(tmp_path, monkeypatch)
    experimento = tracker.set_experiment("treino-especializado")
    client = tracker.tracking.MlflowClient()
    client.delete_experiment(experimento.experiment_id)

    configurar_mlflow("treino-especializado")

    restaurado = client.get_experiment(experimento.experiment_id)
    assert restaurado.lifecycle_stage == "active"


def test_treino_global_registra_parametros_epocas_e_checkpoint(tmp_path, monkeypatch):
    pytest.importorskip("torch")
    pytest.importorskip("sklearn")
    from mlops import global_training

    tracker = _runs_mlflow(tmp_path, monkeypatch)
    dataset_path = tmp_path / "dataset.csv"
    with dataset_path.open("w", encoding="utf-8", newline="") as arquivo:
        escritor = csv.writer(arquivo)
        escritor.writerow(("text", "storypoints"))
        escritor.writerows((f"tarefa {indice}", indice + 1) for indice in range(4))

    monkeypatch.setattr(global_training, "MIN_AMOSTRAS_GLOBAL", 2)
    monkeypatch.setattr(
        global_training,
        "_ajustar_embeddings",
        lambda textos, usar_cache: np.random.default_rng(42).normal(
            size=(len(textos), 4)
        ).astype(np.float32),
    )
    modelo_path = tmp_path / "modelos" / "rede_neural.pt"
    global_training.treinar_modelo_global(
        dataset_path=dataset_path,
        metadata_path=tmp_path / "metadata.json",
        modelo_path=modelo_path,
        epochs=2,
        batch_size=2,
        pca_dims=2,
        usar_cache_embeddings=False,
    )

    experimento = tracker.get_experiment_by_name("treino-global")
    runs = tracker.tracking.MlflowClient().search_runs([experimento.experiment_id])
    assert len(runs) == 1
    run = runs[0]
    assert run.data.params["amostras"] == "4"
    assert run.data.params["pca_dims"] == "2"
    metricas = tracker.tracking.MlflowClient().get_metric_history(
        run.info.run_id, "erro_treino"
    )
    assert len(metricas) == 2
    assert {
        "treino_mae_sp",
        "treino_rmse_sp",
        "treino_mdae_sp",
        "treino_msle",
        "treino_r2",
        "treino_erro_medio_assinado_sp",
        "treino_dentro_1_sp_pct",
    } <= run.data.metrics.keys()
    arquivos = tracker.tracking.MlflowClient().list_artifacts(
        run.info.run_id, "modelo"
    )
    assert any(arquivo.path.endswith("rede_neural.pt") for arquivo in arquivos)


def test_metricas_de_treino_usam_pontos_arredondados():
    metricas = calcular_metricas_story_points([4, 5], [3.4, 7.2])

    assert metricas == {
        "mae_sp": 1.5,
        "rmse_sp": pytest.approx((2.5) ** 0.5),
        "mdae_sp": 1.5,
        "msle": pytest.approx(
            (np.square(np.log1p(4) - np.log1p(3))
             + np.square(np.log1p(5) - np.log1p(7))) / 2
        ),
        "r2": -9.0,
        "erro_medio_assinado_sp": -0.5,
        "dentro_1_sp_pct": 50.0,
    }


@pytest.mark.parametrize(
    ("reais", "previsoes"),
    [([4], [3]), ([4, 4], [3, 5])],
)
def test_r2_omitido_quando_nao_e_definido(reais, previsoes):
    metricas = calcular_metricas_story_points(reais, previsoes)

    assert "r2" not in metricas
    assert "mdae_sp" in metricas
    assert "msle" in metricas
