import csv

import mlflow
import numpy as np
import pytest

from mlops.tracking import registrar_metricas_etapa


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
    assert runs[0].data.metrics == {
        "previsto": 4.0,
        "real": 6.0,
        "erro": 2.0,
        "erro_assinado": 2.0,
    }


def test_conclusao_sem_previsao_ainda_registra_valor_real(tmp_path, monkeypatch):
    tracker = _runs_mlflow(tmp_path, monkeypatch)

    registrar_metricas_etapa(story_points_previstos=None, story_points_reais=3)

    experimento = tracker.get_experiment_by_name("monitoramento")
    runs = tracker.tracking.MlflowClient().search_runs([experimento.experiment_id])
    assert len(runs) == 1
    assert runs[0].data.metrics == {"real": 3.0}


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
    arquivos = tracker.tracking.MlflowClient().list_artifacts(
        run.info.run_id, "modelo"
    )
    assert any(arquivo.path.endswith("rede_neural.pt") for arquivo in arquivos)
