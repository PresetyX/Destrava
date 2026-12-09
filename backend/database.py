import sqlite3
from pathlib import Path

from sqlalchemy.orm import DeclarativeBase


RAIZ_PROJETO = Path(__file__).resolve().parents[1]
CAMINHO_BANCO_EVENTOS = RAIZ_PROJETO / "data" / "eventos.db"
TABELA_EVENTOS = "eventos"


class Base(DeclarativeBase):
    pass


def inicializar_banco_eventos() -> None:
    CAMINHO_BANCO_EVENTOS.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(CAMINHO_BANCO_EVENTOS) as conexao:
        conexao.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABELA_EVENTOS} (
                id TEXT PRIMARY KEY,
                storypoints INTEGER,
                texto_tarefa TEXT,
                projeto_id TEXT
            )
            """
        )
        colunas = {
            linha[1]
            for linha in conexao.execute(f"PRAGMA table_info({TABELA_EVENTOS})").fetchall()
        }
        if "texto_tarefa" not in colunas:
            conexao.execute(f"ALTER TABLE {TABELA_EVENTOS} ADD COLUMN texto_tarefa TEXT")
        if "projeto_id" not in colunas:
            conexao.execute(f"ALTER TABLE {TABELA_EVENTOS} ADD COLUMN projeto_id TEXT")
        if "concluido_em" not in colunas:
            conexao.execute(f"ALTER TABLE {TABELA_EVENTOS} ADD COLUMN concluido_em TEXT")


def buscar_storypoints_evento(id_evento: str) -> int | None:
    inicializar_banco_eventos()
    with sqlite3.connect(CAMINHO_BANCO_EVENTOS) as conexao:
        resultado = conexao.execute(
            f"SELECT storypoints FROM {TABELA_EVENTOS} WHERE id = ?",
            (id_evento,),
        ).fetchone()
    return None if resultado is None else resultado[0]


def buscar_contexto_evento(id_evento: str) -> dict | None:
    inicializar_banco_eventos()
    with sqlite3.connect(CAMINHO_BANCO_EVENTOS) as conexao:
        resultado = conexao.execute(
            f"SELECT storypoints, texto_tarefa, projeto_id FROM {TABELA_EVENTOS} WHERE id = ?",
            (id_evento,),
        ).fetchone()
    if resultado is None:
        return None
    return {
        "story_points": resultado[0],
        "texto_tarefa": resultado[1],
        "projeto_id": resultado[2],
    }


def _extrair_texto_evento(evento: dict) -> str | None:
    texto = evento.get("texto_tarefa")
    if isinstance(texto, str) and texto.strip():
        return texto.strip()
    titulo = (evento.get("titulo") or evento.get("summary") or "").strip()
    descricao = (evento.get("descricao") or evento.get("description") or "").strip()
    partes = [p for p in (titulo, descricao) if p]
    return ". ".join(partes) if partes else None


def salvar_storypoints_eventos(
    eventos: list[dict],
    projeto_id: str | None = None,
) -> None:
    inicializar_banco_eventos()
    registros = [
        (
            evento["id"],
            evento.get("story_points", 0),
            _extrair_texto_evento(evento),
            evento.get("projeto_id") or projeto_id,
        )
        for evento in eventos
        if isinstance(evento, dict)
        and isinstance(evento.get("id"), str)
        and isinstance(evento.get("story_points"), int)
    ]
    with sqlite3.connect(CAMINHO_BANCO_EVENTOS) as conexao:
        conexao.executemany(
            f"""
            INSERT OR REPLACE INTO {TABELA_EVENTOS} (id, storypoints, texto_tarefa, projeto_id)
            VALUES (?, ?, ?, ?)
            """,
            registros,
        )


def registrar_conclusao(
    id_evento: str, concluido_em: str, projeto_id: str | None = None
) -> dict | None:
    """Marca o evento como concluído e devolve o progresso do projeto dele.

    projeto_id: o projeto gravado no próprio evento do Google. Completa o banco
    quando ele não conhece o evento ou não sabe o projeto dele.
    Returns: {"concluidas", "total"} das sessões (eventos) do mesmo projeto,
    ou None quando o projeto do evento é desconhecido ou o plano não foi
    agendado nesta máquina.
    """
    inicializar_banco_eventos()
    with sqlite3.connect(CAMINHO_BANCO_EVENTOS) as conexao:
        if projeto_id:
            conexao.execute(
                f"INSERT OR IGNORE INTO {TABELA_EVENTOS} (id, projeto_id) VALUES (?, ?)",
                (id_evento, projeto_id),
            )
            conexao.execute(
                f"UPDATE {TABELA_EVENTOS} SET projeto_id = ? WHERE id = ? AND projeto_id IS NULL",
                (projeto_id, id_evento),
            )
        conexao.execute(
            f"UPDATE {TABELA_EVENTOS} SET concluido_em = COALESCE(concluido_em, ?) WHERE id = ?",
            (concluido_em, id_evento),
        )
        linha = conexao.execute(
            f"SELECT projeto_id FROM {TABELA_EVENTOS} WHERE id = ?", (id_evento,)
        ).fetchone()
        if not linha or not linha[0]:
            return None
        total, concluidas, agendadas = conexao.execute(
            f"SELECT COUNT(*), COUNT(concluido_em), COUNT(storypoints) "
            f"FROM {TABELA_EVENTOS} WHERE projeto_id = ?",
            (linha[0],),
        ).fetchone()
    # Só o agendamento grava as sessões com story points. Sem nenhuma delas, o
    # plano foi agendado em outra máquina: este banco não sabe o total, e o
    # progresso ficaria falso ("1 de 1", projeto concluído).
    if not agendadas:
        return None
    return {"concluidas": int(concluidas), "total": int(total)}


def remover_eventos(ids_eventos: list[str]) -> int:
    """Tira do banco os eventos excluídos da agenda.

    Assim uma sessão apagada deixa de contar no total do projeto, e o
    progresso pode chegar a 100%. Returns: quantos registros foram removidos.
    """
    ids = [id_evento for id_evento in ids_eventos if isinstance(id_evento, str) and id_evento]
    if not ids:
        return 0
    inicializar_banco_eventos()
    with sqlite3.connect(CAMINHO_BANCO_EVENTOS) as conexao:
        cursor = conexao.executemany(
            f"DELETE FROM {TABELA_EVENTOS} WHERE id = ?", [(id_evento,) for id_evento in ids]
        )
        return cursor.rowcount
