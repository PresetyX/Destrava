"""Tela de parabéns: progresso do projeto ao concluir uma etapa."""

import backend.calendario as calendario
import backend.database as database


def test_conclusao_conta_as_sessoes_concluidas_do_projeto(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "CAMINHO_BANCO_EVENTOS", tmp_path / "eventos.db")
    database.salvar_storypoints_eventos(
        [{"id": f"e{n}", "story_points": 3, "texto_tarefa": f"Etapa {n}"} for n in range(1, 5)],
        projeto_id="p1",
    )
    database.salvar_storypoints_eventos(
        [{"id": "outro", "story_points": 2, "texto_tarefa": "x"}], projeto_id="p2"
    )

    assert database.registrar_conclusao("e1", "2026-12-10T10:00:00-03:00") == {"concluidas": 1, "total": 4}
    assert database.registrar_conclusao("e3", "2026-12-10T11:00:00-03:00") == {"concluidas": 2, "total": 4}
    # Concluir de novo não conta duas vezes.
    assert database.registrar_conclusao("e3", "2026-12-11T11:00:00-03:00") == {"concluidas": 2, "total": 4}


def test_evento_sem_projeto_nao_tem_progresso(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "CAMINHO_BANCO_EVENTOS", tmp_path / "eventos.db")
    database.salvar_storypoints_eventos([{"id": "solto", "story_points": 2}])

    assert database.registrar_conclusao("solto", "2026-12-10T10:00:00-03:00") is None
    assert database.registrar_conclusao("nao-existe", "2026-12-10T10:00:00-03:00") is None


def test_conquista_junta_story_points_e_progresso(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "CAMINHO_BANCO_EVENTOS", tmp_path / "eventos.db")
    database.salvar_storypoints_eventos(
        [{"id": "a", "story_points": 5}, {"id": "b", "story_points": 3}], projeto_id="p"
    )

    assert calendario._conquista("a") == {"story_points": 5, "progresso": {"concluidas": 1, "total": 2}}


def test_falha_no_banco_nao_derruba_a_conclusao(monkeypatch):
    def quebra(*_):
        raise RuntimeError("disco cheio")

    monkeypatch.setattr(calendario, "buscar_storypoints_evento", quebra)

    assert calendario._conquista("a") == {"story_points": None, "progresso": None}


def test_projeto_gravado_no_evento_completa_o_banco(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "CAMINHO_BANCO_EVENTOS", tmp_path / "eventos.db")
    database.salvar_storypoints_eventos(
        [{"id": "a", "story_points": 3}, {"id": "b", "story_points": 3}], projeto_id="p"
    )
    # "c" foi criado em outra máquina: o banco não o conhece, mas o evento sabe o projeto.
    assert database.registrar_conclusao("c", "2026-12-10T10:00:00-03:00", "p") == {"concluidas": 1, "total": 3}
    # "a" sem projeto no banco antigo também é completado.
    database.salvar_storypoints_eventos([{"id": "d", "story_points": 2}])
    assert database.registrar_conclusao("d", "2026-12-10T11:00:00-03:00", "p") == {"concluidas": 2, "total": 4}


def test_projeto_do_evento_vem_das_propriedades_privadas():
    evento = {"extendedProperties": {"private": {"meta": "TCC", "projeto_id": "abc123"}}}

    assert calendario._projeto_do_evento(evento) == "abc123"
    assert calendario._projeto_do_evento({}) is None


def test_criar_grava_o_projeto_no_evento_do_google():
    from datetime import datetime, timedelta

    from destrava.core import config
    from destrava.tools.criar import criar_evento_google

    corpos = []

    class Servico:
        def events(self):
            return self

        def insert(self, calendarId, body):
            corpos.append(body)
            return self

        def execute(self):
            return {"id": "novo"}

    inicio = datetime.now(config.FUSO).replace(microsecond=0) + timedelta(days=1)
    criar_evento_google(
        {"titulo": "[Destrava] Etapa 1", "inicio": inicio.isoformat(),
         "fim": (inicio + timedelta(hours=1)).isoformat(), "meta": "TCC", "projeto_id": "abc123"},
        Servico(),
    )

    assert corpos[0]["extendedProperties"] == {"private": {"meta": "TCC", "projeto_id": "abc123"}}


def test_sessao_excluida_sai_do_total_e_o_projeto_chega_a_100(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "CAMINHO_BANCO_EVENTOS", tmp_path / "eventos.db")
    database.salvar_storypoints_eventos(
        [{"id": i, "story_points": 2} for i in ("a", "b", "c")], projeto_id="p"
    )
    database.registrar_conclusao("a", "2026-12-10T10:00:00-03:00")

    assert database.remover_eventos(["c", "nao-existe", ""]) == 1
    assert database.registrar_conclusao("b", "2026-12-10T11:00:00-03:00") == {"concluidas": 2, "total": 2}


def test_plano_agendado_em_outra_maquina_nao_mostra_progresso_falso(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "CAMINHO_BANCO_EVENTOS", tmp_path / "eventos.db")

    # O banco deste PC não tem nenhuma sessão do projeto "p": o evento só traz o código.
    assert database.registrar_conclusao("x", "2026-12-10T10:00:00-03:00", "p") is None
    assert database.registrar_conclusao("y", "2026-12-10T11:00:00-03:00", "p") is None


class _GoogleDoProjeto:
    """Google Agenda falso: filtra os eventos pelo projeto_id escondido."""

    def __init__(self, eventos, falhar=False):
        self.eventos = eventos
        self.falhar = falhar
        self.filtros = []

    def events(self):
        return self

    def list(self, **parametros):
        self.filtros.append(parametros.get("privateExtendedProperty"))
        self._parametros = parametros
        return self

    def execute(self):
        if self.falhar:
            raise RuntimeError("Google fora do ar")
        chave, valor = self._parametros["privateExtendedProperty"].split("=", 1)
        return {"items": [
            e for e in self.eventos
            if e.get("extendedProperties", {}).get("private", {}).get(chave) == valor
        ]}


def _sessao(id_evento, projeto="a3f9", concluida=False, status="confirmed"):
    privado = {"projeto_id": projeto}
    if concluida:
        privado["concluido"] = "true"
    return {"id": id_evento, "status": status, "extendedProperties": {"private": privado}}


def test_progresso_vem_do_google_mesmo_em_outro_pc(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "CAMINHO_BANCO_EVENTOS", tmp_path / "eventos.db")
    # Banco vazio, como no PC de quem não agendou o plano.
    google = _GoogleDoProjeto([
        _sessao("e1", concluida=True),   # concluída pelo amigo
        _sessao("e2", concluida=True),   # concluída por você
        _sessao("e3"),                    # a desta conclusão (ainda sem a marca na lista)
        _sessao("e4"), _sessao("e5"),
        _sessao("e6", status="cancelled"),
        _sessao("outro", projeto="zzz", concluida=True),
    ])

    conquista = calendario._conquista("e3", "a3f9", google)

    assert conquista["progresso"] == {"concluidas": 3, "total": 5}
    assert google.filtros == ["projeto_id=a3f9"]


def test_sessao_que_o_google_ainda_nao_listou_conta_como_feita(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "CAMINHO_BANCO_EVENTOS", tmp_path / "eventos.db")
    google = _GoogleDoProjeto([_sessao("e1", concluida=True), _sessao("e2")])

    assert calendario._conquista("nova", "a3f9", google)["progresso"] == {"concluidas": 2, "total": 3}


def test_google_fora_do_ar_volta_para_o_banco_local(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "CAMINHO_BANCO_EVENTOS", tmp_path / "eventos.db")
    database.salvar_storypoints_eventos(
        [{"id": "a", "story_points": 3}, {"id": "b", "story_points": 3}], projeto_id="a3f9"
    )

    conquista = calendario._conquista("a", "a3f9", _GoogleDoProjeto([], falhar=True))

    assert conquista == {"story_points": 3, "progresso": {"concluidas": 1, "total": 2}}
