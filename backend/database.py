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
