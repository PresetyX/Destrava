"""Conclusão de etapa -> dataset do modelo global (backend/calendario.py)."""

import backend.calendario as calendario


def test_amostra_global_chama_o_registro_sem_parametro_inexistente(monkeypatch):
    chamadas = []

    def registrar(texto, story_points, *, dataset_path=None, metadata_path=None):
        chamadas.append((texto, story_points))

    monkeypatch.setitem(vars(calendario), "registrar_e_atualizar_global", registrar)
    monkeypatch.setattr(calendario, "buscar_contexto_evento", lambda _id: {"texto_tarefa": "Criar login"})
    monkeypatch.setattr(calendario.pomodoro, "MINUTOS_POR_STORY_POINT", 30)

    calendario._registrar_amostra_global("a", {}, 90, 1.0)

    assert chamadas == [("Criar login", 3)]
