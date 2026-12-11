import pytest

from backend import database, perfil
from destrava.core import config, pomodoro


@pytest.fixture(autouse=True)
def perfil_isolado(tmp_path, monkeypatch):
    """Cada teste começa com sono, hora livre e story points de fábrica e um perfis.json vazio."""
    monkeypatch.setattr(perfil, "CAMINHO_PERFIS", tmp_path / "perfis.json")
    # Nenhum teste grava no data/eventos.db de verdade.
    monkeypatch.setattr(database, "CAMINHO_BANCO_EVENTOS", tmp_path / "eventos.db")
    monkeypatch.setattr(perfil, "_email_ativo", None)
    monkeypatch.setattr(config, "HORARIO_DORMIR", perfil._PADRAO_DORMIR)
    monkeypatch.setattr(config, "HORARIO_ACORDAR", perfil._PADRAO_ACORDAR)
    monkeypatch.setattr(pomodoro, "MINUTOS_POR_STORY_POINT", perfil._PADRAO_MINUTOS_SP)
    monkeypatch.setattr(config, "DURACAO_MINIMA_LIVRE", config.DURACAO_MINIMA_LIVRE)
    monkeypatch.setattr(config, "HORARIOS_FIXOS", [])


@pytest.fixture(autouse=True)
def mlflow_isolado(tmp_path, monkeypatch):
    """Nenhum teste grava no mlops/mlflow.db nem na pasta mlruns/ de verdade."""
    uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
    monkeypatch.setenv("MLFLOW_TRACKING_URI", uri)
    try:
        import mlflow
        from mlops import tracking
    except ImportError:
        return

    def configurar_mlflow(experimento):
        mlflow.set_tracking_uri(uri)
        if mlflow.get_experiment_by_name(experimento) is None:
            # Os artefatos (arquivos dos modelos) também ficam na pasta temporária.
            mlflow.create_experiment(experimento, artifact_location=(tmp_path / "mlruns").as_uri())
        mlflow.set_experiment(experimento)
        return mlflow

    monkeypatch.setattr(tracking, "configurar_mlflow", configurar_mlflow)
