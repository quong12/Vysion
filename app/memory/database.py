import sqlite3
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone

from app.memory.models import MemoryType, MemoryStatus

# Les anciens appels sur fixtures peuvent injecter une base temporaire.
DB_PATH: Path | None = None


class DatabasePathRequired(ValueError):
    """Une opération de stockage doit choisir sa base."""


def require_database_path(db_path: str | Path | None = None) -> Path:
    path = db_path if db_path is not None else DB_PATH
    if path is None:
        raise DatabasePathRequired("Indique un chemin SQLite explicite (db_path).")
    return Path(path)


def initialize_database(*, db_path: str | Path | None = None):
    """Crée le schéma sur le chemin choisi."""
    path = require_database_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(path)) as conn:
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content TEXT NOT NULL,
                    source TEXT NOT NULL,
                    event_date TEXT,
                    privacy TEXT NOT NULL DEFAULT 'private',
                    created_at TEXT NOT NULL,
                    memory_type TEXT NOT NULL DEFAULT 'legacy',
                    status TEXT NOT NULL DEFAULT 'unverified'
                )
            """)

            columns = {
                row[1]
                for row in conn.execute("PRAGMA table_info(memories)")
            }

            # Migration des anciennes bases
            if "memory_type" not in columns:
                conn.execute("""
                    ALTER TABLE memories
                    ADD COLUMN memory_type TEXT
                    NOT NULL DEFAULT 'legacy'
                """)

            if "status" not in columns:
                conn.execute("""
                    ALTER TABLE memories
                    ADD COLUMN status TEXT
                    NOT NULL DEFAULT 'unverified'
                """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS memory_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_memory_id INTEGER NOT NULL,
                    target_memory_id INTEGER NOT NULL,
                    relation_type TEXT NOT NULL,
                    justification TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'unverified',
                    created_at TEXT NOT NULL,

                    FOREIGN KEY (source_memory_id)
                        REFERENCES memories(id),

                    FOREIGN KEY (target_memory_id)
                        REFERENCES memories(id),

                    CHECK (source_memory_id != target_memory_id),

                    UNIQUE (
                        source_memory_id,
                        target_memory_id,
                        relation_type
                    )
                )
            """)



def add_memory(
    content,
    source,
    event_date=None,
    memory_type=MemoryType.DECLARATION,
    status=MemoryStatus.UNVERIFIED,
    *,
    db_path: str | Path | None = None,
):
    """Enregistre un souvenir avec sa provenance intellectuelle."""
    if not content.strip() or not source.strip():
        raise ValueError("Contenu et source obligatoires.")

    if not isinstance(memory_type, MemoryType):
        raise ValueError("Type de mémoire invalide.")

    if not isinstance(status, MemoryStatus):
        raise ValueError("Statut de mémoire invalide.")

    path = require_database_path(db_path)
    initialize_database(db_path=path)

    created_at = datetime.now(timezone.utc).isoformat()

    with closing(sqlite3.connect(path)) as conn:
        with conn:
            cursor = conn.execute("""
                INSERT INTO memories (
                    content, source, event_date,
                    privacy, created_at, memory_type, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                content,
                source,
                event_date,
                "private",
                created_at,
                memory_type.value,
                status.value
            ))

            return cursor.lastrowid


def get_memories(*, db_path: str | Path | None = None):
    """Retourne les souvenirs enregistrés."""
    path = require_database_path(db_path)
    initialize_database(db_path=path)

    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row

        rows = conn.execute("""
            SELECT * FROM memories
            ORDER BY id
        """).fetchall()

        return [dict(row) for row in rows]
