"""Configuração e registros compartilhados do MLflow."""

from __future__ import annotations

import os
from typing import Any

import numpy as np
from numpy.typing import ArrayLike


def configurar_mlflow(experimento: str) -> Any:
    """Configura o armazenamento local padrão ou a URI definida pelo operador."""
    import mlflow
    from mlflow.entities import ViewType
    from mlflow.exceptions import MlflowException

    mlflow.set_tracking_uri(
        os.environ.get("MLFLOW_TRACKING_URI", "sqlite:///mlops/mlflow.db")
    )
    try:
        mlflow.set_experiment(experimento)
    except MlflowException:
        client = mlflow.tracking.MlflowClient()
        experimento_excluido = next(
            (
                item for item in client.search_experiments(view_type=ViewType.ALL)
                if item.name == experimento and item.lifecycle_stage == "deleted"
            ),
            None,
        )
        if experimento_excluido is None:
            raise
        client.restore_experiment(experimento_excluido.experiment_id)
        mlflow.set_experiment(experimento)
    return mlflow


def calcular_metricas_story_points(
    reais: ArrayLike,
    previsoes: ArrayLike,
    prefixo: str = "",
) -> dict[str, float]:
    """Calcula métricas em pontos após o mesmo arredondamento da inferência."""
    valores_reais = np.asarray(reais, dtype=np.float64).reshape(-1)
    valores_previstos_brutos = np.asarray(previsoes, dtype=np.float64).reshape(-1)
    if valores_reais.size == 0 or valores_reais.shape != valores_previstos_brutos.shape:
        raise ValueError("Reais e previsões devem ter a mesma quantidade positiva de valores.")
    valores_previstos = np.maximum(1, np.rint(valores_previstos_brutos))
    if (
        np.any(valores_reais < 0)
        or not np.all(np.isfinite(valores_reais))
        or not np.all(np.isfinite(valores_previstos_brutos))
    ):
        raise ValueError("Reais e previsões devem ser finitos, e os reais não negativos.")

    erros = valores_reais - valores_previstos
    erros_abs = np.abs(erros)
    metricas = {
        f"{prefixo}mae_sp": float(np.mean(erros_abs)),
        f"{prefixo}rmse_sp": float(np.sqrt(np.mean(np.square(erros)))),
        f"{prefixo}mdae_sp": float(np.median(erros_abs)),
        f"{prefixo}msle": float(np.mean(
            np.square(np.log1p(valores_reais) - np.log1p(valores_previstos))
        )),
        f"{prefixo}erro_medio_assinado_sp": float(np.mean(erros)),
        f"{prefixo}dentro_1_sp_pct": float(np.mean(erros_abs <= 1) * 100),
    }
    variancia_total = float(np.sum(np.square(valores_reais - np.mean(valores_reais))))
    if valores_reais.size >= 2 and variancia_total > 0:
        metricas[f"{prefixo}r2"] = float(
            1 - np.sum(np.square(erros)) / variancia_total
        )
    return metricas


def registrar_metricas_etapa(
    story_points_previstos: int | None,
    story_points_reais: int | None,
) -> None:
    """Registra uma conclusão; métricas de erro exigem os dois valores."""
    mlflow = configurar_mlflow("monitoramento")
    with mlflow.start_run(run_name="etapa-concluida"):
        if story_points_previstos is not None:
            mlflow.log_metric("previsto", story_points_previstos)
        if story_points_reais is not None:
            mlflow.log_metric("real", story_points_reais)
        if story_points_previstos is not None and story_points_reais is not None:
            erro_assinado = story_points_reais - story_points_previstos
            metricas = {
                "erro": abs(erro_assinado),
                "erro_assinado": erro_assinado,
                "dentro_1_sp": float(abs(erro_assinado) <= 1),
                "mdae_sp": float(abs(erro_assinado)),
            }
            if story_points_reais > 0:
                metricas["msle"] = float(
                    np.square(
                        np.log1p(story_points_reais)
                        - np.log1p(story_points_previstos)
                    )
                )
                metricas["erro_percentual"] = (
                    abs(erro_assinado) / story_points_reais * 100
                )
            mlflow.log_metrics(metricas)
