
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.memory import database
from app.memory.models import RelationType, MemoryStatus


def add_link(
    source_id: int,
    target_id: int,
    relation_type: RelationType,
    justification: str,
    status: MemoryStatus = MemoryStatus.UNVERIFIED,
    *,
    db_path: str | Path | None = None,
):
    """Crée une relation entre deux souvenirs."""

    if source_id == target_id:
        raise ValueError("Un souvenir ne peut pas se relier à lui-même.")

    if not isinstance(relation_type, RelationType):
        raise ValueError("Type de relation invalide.")

    if not isinstance(status, MemoryStatus):
        raise ValueError("Statut invalide.")

    if not justification.strip():
        raise ValueError("Justification obligatoire.")

    path = database.require_database_path(db_path)
    database.initialize_database(db_path=path)

    created_at = datetime.now(timezone.utc).isoformat()

    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")

        with conn:
            cursor = conn.execute("""
                INSERT INTO memory_links (
                    source_memory_id,
                    target_memory_id,
                    relation_type,
                    justification,
                    status,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                source_id,
                target_id,
                relation_type.value,
                justification,
                status.value,
                created_at
            ))

            return cursor.lastrowid


def get_links(memory_id: int, *, db_path: str | Path | None = None):
    """Retrouve les relations associées à un souvenir."""

    path = database.require_database_path(db_path)
    database.initialize_database(db_path=path)

    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row

        rows = conn.execute("""
            SELECT *
            FROM memory_links
            WHERE source_memory_id = ?
               OR target_memory_id = ?
            ORDER BY id
        """, (memory_id, memory_id)).fetchall()

        return [dict(row) for row in rows]
