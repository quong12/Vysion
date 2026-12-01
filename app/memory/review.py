"""Révision locale et explicite des déclarations extraites d'une conversation."""

import json
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

from app.conversation.store import now
from app.evaluation.extraction import find_source_spans
from app.memory.jobs import connect_existing
from app.memory.sources import SourceChangedError, content_digest, read_source_message


class ReviewConflictError(RuntimeError):
    """La révision a évolué ou une décision a déjà été prise."""


def initialize_review(db_path: str | Path) -> None:
    """Installe la révision sur une base V0.7, sans examiner les messages."""
    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("SELECT id FROM memory_candidates LIMIT 0")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS memory_candidate_reviews (
                candidate_id INTEGER PRIMARY KEY
                    REFERENCES memory_candidates(id) ON DELETE CASCADE,
                revision INTEGER NOT NULL CHECK (revision > 0),
                status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected')),
                edited_content TEXT,
                reviewed_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_memory_candidates_conversation
            ON memory_candidates(source_conversation_id, id)
        """)
        # Le déclencheur V0.7 supprime déjà le candidat quand la source change.
        # Les déclencheurs couvrent aussi les connexions SQL sans clés étrangères.
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS memory_remove_candidate_review
            AFTER DELETE ON memory_candidates
            BEGIN
                DELETE FROM memory_candidate_reviews WHERE candidate_id = OLD.id;
            END
        """)
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS memory_remove_candidates_for_deleted_message
            AFTER DELETE ON conversation_messages
            BEGIN
                DELETE FROM memory_candidates WHERE source_message_id = OLD.id;
            END
        """)
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS memory_remove_candidates_for_deleted_conversation
            AFTER DELETE ON conversations
            BEGIN
                DELETE FROM memory_candidates WHERE source_conversation_id = OLD.id;
            END
        """)


REVIEW_QUERY = """
    SELECT c.*, CASE
             WHEN revoked.source_message_id IS NOT NULL OR c.temporal_status = 'retracted'
                  OR (partial.source_message_id IS NOT NULL AND c.preference_topic IS NULL AND c.pipeline_version <> '0.14') THEN 'retracted'
             WHEN c.temporal_status IS NOT NULL AND c.temporal_status <> 'current' THEN c.temporal_status
             WHEN c.extractor_model = 'regle-preference-fr' AND c.pipeline_version = '0.10'
                  AND c.current_preference_key IS NULL THEN 'superseded'
             ELSE COALESCE(r.status, 'pending')
           END AS review_status,
           COALESCE(revoked.retracted_at, c.temporal_retracted_at) AS retracted_at,
           COALESCE(revoked.correction_message_id, c.temporal_correction_id) AS correction_message_id,
           COALESCE(r.revision, 0) AS revision, r.edited_content, r.reviewed_at
    FROM memory_candidates AS c
    LEFT JOIN memory_candidate_reviews AS r ON r.candidate_id = c.id
    LEFT JOIN memory_retractions AS revoked ON revoked.source_message_id = c.source_message_id
    LEFT JOIN memory_partial_retractions AS partial ON partial.source_message_id = c.source_message_id
"""


def _decode_review(row: sqlite3.Row) -> dict:
    review = dict(row)
    try:
        review["source_spans"] = json.loads(review["source_spans"])
    except (ValueError, TypeError) as error:
        raise SourceChangedError("Les positions du candidat sont invalides.") from error
    return review


def _read_review(conn: sqlite3.Connection, candidate_id: int) -> dict:
    if type(candidate_id) is not int or candidate_id < 1:
        raise ValueError("L'identifiant du candidat doit être un entier strictement positif.")
    row = conn.execute(REVIEW_QUERY + "WHERE c.id = ?", (candidate_id,)).fetchone()
    if row is None:
        raise LookupError("Candidat introuvable ou source supprimée ou modifiée.")
    return _decode_review(row)


def _verify_provenance(conn: sqlite3.Connection, review: dict) -> str:
    try:
        source = read_source_message(conn, review["source_message_id"])
    except LookupError as error:
        raise SourceChangedError("La source du candidat est indisponible.") from error
    if (
        source["conversation_id"] != review["source_conversation_id"]
        or source["role"] != "user"
        or review["source_role"] != source["role"]
        or source["created_at"] != review["source_created_at"]
        or content_digest(source["content"]) != review["source_content_sha256"]
    ):
        raise SourceChangedError("La source du candidat a changé.")
    spans = find_source_spans(source["content"], review["content"])
    if not spans or spans != review["source_spans"]:
        raise SourceChangedError("La citation ou ses positions diffèrent de la source.")
    return source["content"]


def list_candidate_reviews(db_path: str | Path, *, source_conversation_id: int) -> list[dict]:
    """Liste les citations et états de révision d'une conversation."""
    if type(source_conversation_id) is not int or source_conversation_id < 1:
        raise ValueError("L'identifiant de conversation doit être un entier strictement positif.")
    with closing(connect_existing(db_path, read_only=True)) as conn:
        rows = conn.execute(
            REVIEW_QUERY + "WHERE c.source_conversation_id = ? ORDER BY c.id",
            (source_conversation_id,),
        )
        return [_decode_review(row) for row in rows]


def get_candidate_review(db_path: str | Path, candidate_id: int) -> dict:
    """Retourne le candidat et son message source vérifié pour la relecture."""
    with closing(connect_existing(db_path, read_only=True)) as conn, conn:
        conn.execute("BEGIN")
        review = _read_review(conn, candidate_id)
        return {**review, "source_content": _verify_provenance(conn, review)}


def _write_review(
    db_path: str | Path, candidate_id: int, expected_revision: int,
    status: str, edited_content: str | None = None,
) -> int:
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError("La révision attendue doit être un entier positif ou nul.")

    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        return write_review(conn, candidate_id, expected_revision, status, edited_content)


def write_review(conn, candidate_id, expected_revision, status, edited_content=None) -> int:
    """Vérifie la révision et sa source dans la transaction de l'appelant."""
    review = _read_review(conn, candidate_id)
    if review["review_status"] != "pending" or review["revision"] != expected_revision:
        raise ReviewConflictError("La révision a changé ou la décision est déjà définitive.")
    _verify_provenance(conn, review)

    if status == "approved":
        edited_content = review["edited_content"]

    revision = expected_revision + 1
    conn.execute("""
        INSERT INTO memory_candidate_reviews
            (candidate_id, revision, status, edited_content, reviewed_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(candidate_id) DO UPDATE SET
            revision = excluded.revision, status = excluded.status,
            edited_content = excluded.edited_content, reviewed_at = excluded.reviewed_at
    """, (candidate_id, revision, status, edited_content, now()))
    return revision


def edit_candidate(
    db_path: str | Path, candidate_id: int, content: str, *, expected_revision: int,
) -> int:
    """Enregistre un brouillon relu et renvoie sa révision, sans l'approuver."""
    if not isinstance(content, str) or not content.strip():
        raise ValueError("Le texte relu ne peut pas être vide.")
    return _write_review(db_path, candidate_id, expected_revision, "pending", content)


def approve_candidate(db_path: str | Path, candidate_id: int, *, expected_revision: int) -> int:
    """Approuve la citation ou le brouillon de la révision indiquée."""
    return _write_review(db_path, candidate_id, expected_revision, "approved")


def reject_candidate(db_path: str | Path, candidate_id: int, *, expected_revision: int) -> int:
    """Rejette définitivement le candidat et retire son brouillon."""
    return _write_review(db_path, candidate_id, expected_revision, "rejected")


def get_approved_memories(db_path: str | Path, memory_ids: Sequence[int]) -> list[dict]:
    """Lit les souvenirs choisis, dans l'ordre fourni et sur un même instantané."""
    with closing(connect_existing(db_path, read_only=True)) as conn, conn:
        conn.execute("BEGIN")
        memories = []
        for memory_id in memory_ids:
            review = _read_review(conn, memory_id)
            if review["review_status"] != "approved" or (
                review["preference_topic"] and conn.execute("""
                    SELECT 1 FROM memory_candidates
                    WHERE preference_topic = ? AND temporal_status = 'conflicted'
                """, (review["preference_topic"],)).fetchone()
            ):
                raise LookupError("Le souvenir choisi n'est pas approuvé pour ce rappel.")
            _verify_provenance(conn, review)
            memories.append({
                "id": memory_id,
                "content": review["edited_content"] or review["content"],
                "source_message_id": review["source_message_id"],
                "source_conversation_id": review["source_conversation_id"],
                "reviewed_at": review["reviewed_at"],
            })
        return memories
