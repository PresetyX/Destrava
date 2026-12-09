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
