"""Configuração e registros compartilhados do MLflow."""

from __future__ import annotations

import os
from typing import Any


def configurar_mlflow(experimento: str) -> Any:
    """Configura o armazenamento local padrão ou a URI definida pelo operador."""
    import mlflow

    mlflow.set_tracking_uri(
        os.environ.get("MLFLOW_TRACKING_URI", "sqlite:///mlops/mlflow.db")
    )
    mlflow.set_experiment(experimento)
    return mlflow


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
            mlflow.log_metrics({
                "erro": abs(erro_assinado),
                "erro_assinado": erro_assinado,
            })
