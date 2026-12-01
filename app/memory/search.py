
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from app.memory import database


def initialize_search_index(*, db_path: str | Path | None = None):
    """Crée l'index de recherche sans perdre les souvenirs."""

    path = database.require_database_path(db_path)
    database.initialize_database(db_path=path)

    with closing(sqlite3.connect(path)) as conn:
        with conn:
            # Vérifie si l'index existait déjà.
            index_exists = conn.execute("""
                SELECT 1 FROM sqlite_master
                WHERE type = 'table'
                AND name = 'memories_fts'
            """).fetchone() is not None

            conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts
                USING fts5(
                    content,
                    source,
                    content='memories',
                    content_rowid='id',
                    tokenize='unicode61 remove_diacritics 2'
                )
            """)

            # Indexer automatiquement les nouveaux souvenirs.
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS memories_ai
                AFTER INSERT ON memories
                BEGIN
                    INSERT INTO memories_fts(rowid, content, source)
                    VALUES (new.id, new.content, new.source);
                END
            """)

            # Maintenir l'index lors d'une suppression.
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS memories_ad
                AFTER DELETE ON memories
                BEGIN
                    INSERT INTO memories_fts(
                        memories_fts, rowid, content, source
                    )
                    VALUES (
                        'delete', old.id, old.content, old.source
                    );
                END
            """)

            # Maintenir l'index lors d'une modification.
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS memories_au
                AFTER UPDATE ON memories
                BEGIN
                    INSERT INTO memories_fts(
                        memories_fts, rowid, content, source
                    )
                    VALUES (
                        'delete', old.id, old.content, old.source
                    );

                    INSERT INTO memories_fts(rowid, content, source)
                    VALUES (new.id, new.content, new.source);
                END
            """)

            # Indexer les souvenirs déjà présents une seule fois.
            if not index_exists:
                conn.execute("""
                    INSERT INTO memories_fts(memories_fts)
                    VALUES ('rebuild')
                """)


def search_memories(query: str, limit: int = 20, *, db_path: str | Path | None = None):
    """Recherche des souvenirs par mots-clés."""

    if not isinstance(query, str):
        raise ValueError("La recherche doit être du texte.")

    if not isinstance(limit, int) or limit < 1:
        raise ValueError("La limite doit être positive.")

    path = database.require_database_path(db_path)
    # Évite d'injecter une syntaxe FTS5 non désirée.
    terms = re.findall(r"\w+", query, flags=re.UNICODE)[:8]

    if not terms:
        return []

    # Chaque mot doit être présent, avec recherche par préfixe.
    expression = " AND ".join(
        f'"{term}"*' for term in terms
    )

    initialize_search_index(db_path=path)

    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row

        rows = conn.execute("""
            SELECT
                m.*,
                bm25(memories_fts) AS relevance
            FROM memories_fts
            JOIN memories AS m
                ON m.id = memories_fts.rowid
            WHERE memories_fts MATCH ?
            ORDER BY relevance ASC, m.id DESC
            LIMIT ?
        """, (expression, limit)).fetchall()

        return [dict(row) for row in rows]
