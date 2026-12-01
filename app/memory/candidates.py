"""Candidats isolés des souvenirs utilisables et finalisation transactionnelle."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from app.evaluation.extraction import find_source_spans
from app.memory.jobs import JobClaim, connect_existing, require_claim
from app.memory.sources import SourceChangedError, verify_source_message


def initialize_candidates(db_path: str | Path) -> None:
    """Installer après initialize_jobs, sans lire ni retraiter l'historique."""
    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("SELECT id FROM memory_extraction_jobs LIMIT 0")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS memory_retractions (
                source_message_id INTEGER PRIMARY KEY,
                correction_message_id INTEGER,
                retracted_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_memory_retractions_correction
            ON memory_retractions(correction_message_id)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS memory_candidates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL REFERENCES memory_extraction_jobs(id) ON DELETE CASCADE,
                source_message_id INTEGER NOT NULL REFERENCES conversation_messages(id) ON DELETE CASCADE,
                source_conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                source_role TEXT NOT NULL CHECK (source_role = 'user'),
                source_created_at TEXT NOT NULL,
                source_content_sha256 TEXT NOT NULL,
                content TEXT NOT NULL CHECK (length(content) > 0),
                source_spans TEXT NOT NULL,
                extractor_model TEXT NOT NULL,
                extractor_version TEXT NOT NULL,
                pipeline_version TEXT NOT NULL,
                extracted_at TEXT NOT NULL,
                memory_type TEXT NOT NULL DEFAULT 'declaration' CHECK (memory_type = 'declaration'),
                status TEXT NOT NULL DEFAULT 'unverified' CHECK (status = 'unverified'),
                UNIQUE (source_message_id, source_content_sha256, extractor_model,
                        extractor_version, pipeline_version, content)
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_memory_candidates_job ON memory_candidates(job_id)
        """)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(memory_candidates)")}
        if "current_preference_key" not in columns:
            conn.execute("ALTER TABLE memory_candidates ADD COLUMN current_preference_key TEXT")
        temporal_columns = {
            "preference_topic": "TEXT",
            "temporal_status": (
                "TEXT CHECK (temporal_status IN ('current', 'historical', 'conflicted',"
                " 'uncertain', 'corroborated', 'retracted'))"
            ),
            "period_kind": "TEXT CHECK (period_kind IN ('at', 'since', 'vague'))",
            "period_text": "TEXT",
            "period_start": "TEXT",
            "period_precision": "TEXT CHECK (period_precision IN ('year', 'day'))",
            "superseded_by": "INTEGER REFERENCES memory_candidates(id) ON DELETE SET NULL",
            "temporal_retracted_at": "TEXT",
            "temporal_correction_id": "INTEGER",
            "retraction_reason": "TEXT CHECK (retraction_reason IN ('test'))",
        }
        for name, definition in temporal_columns.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE memory_candidates ADD COLUMN {name} {definition}")
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_memory_candidates_timeline
            ON memory_candidates(preference_topic, temporal_status, source_message_id)
            WHERE preference_topic IS NOT NULL
        """)
        # Une source composée reste disponible pour ses autres clauses vérifiées.
        # L'extraction libre ne doit plus recevoir ni réutiliser le message entier.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS memory_partial_retractions (
                source_message_id INTEGER PRIMARY KEY
            )
        """)
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_candidates_current_preference
            ON memory_candidates(current_preference_key)
            WHERE current_preference_key IS NOT NULL
        """)
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS memory_invalidate_changed_source
            AFTER UPDATE OF content, role, conversation_id, created_at ON conversation_messages
            WHEN OLD.content IS NOT NEW.content OR OLD.role IS NOT NEW.role
                OR OLD.conversation_id IS NOT NEW.conversation_id
                OR OLD.created_at IS NOT NEW.created_at
            BEGIN
                DELETE FROM memory_candidates WHERE source_message_id = NEW.id;
            END
        """)
        from app.memory.assertions import initialize_assertions

        initialize_assertions(conn)


def _candidate_values(candidate: dict, claim: JobClaim, source: dict, extracted_at: str) -> tuple:
    expected = {
        "source_message_id": source["id"],
        "source_conversation_id": source["conversation_id"],
        "source_role": "user",
        "source_created_at": source["created_at"],
        "source_content_sha256": source["content_sha256"],
        "extractor_model": claim.extractor_model,
        "extractor_version": claim.extractor_version,
        "extracted_at": extracted_at,
        "memory_type": "declaration",
        "status": "unverified",
    }
    if any(candidate.get(key) != value for key, value in expected.items()):
        raise ValueError("Provenance ou statut du candidat invalide.")
    quote = candidate.get("content")
    if not isinstance(quote, str) or not quote.strip():
        raise ValueError("Citation vide ou invalide.")
    spans = find_source_spans(source["content"], quote)
    if not spans or candidate.get("source_spans") != spans:
        raise ValueError("Citation ou positions absentes de la source.")
    return (
        claim.id, source["id"], source["conversation_id"], "user", source["created_at"],
        source["content_sha256"], quote, json.dumps(spans), claim.extractor_model,
        claim.extractor_version, claim.pipeline_version, extracted_at,
    )


def insert_candidate(conn: sqlite3.Connection, values: tuple, *, current_preference_key: str | None = None):
    return conn.execute("""
        INSERT INTO memory_candidates (
            job_id, source_message_id, source_conversation_id, source_role,
            source_created_at, source_content_sha256, content, source_spans,
            extractor_model, extractor_version, pipeline_version, extracted_at, current_preference_key
        )
        SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        WHERE NOT EXISTS (SELECT 1 FROM memory_retractions WHERE source_message_id = ?)
        ON CONFLICT (source_message_id, source_content_sha256, extractor_model,
                     extractor_version, pipeline_version, content) DO NOTHING
    """, (*values, current_preference_key, values[1]))


def complete_job(db_path: str | Path, claim: JobClaim, report: dict, *, persist=None) -> int:
    """Vérifier la source, insérer les candidats et terminer le travail ensemble.

    Aucun appel modèle sous verrou. Une erreur annule tous les candidats de
    cette tentative ; un ancien jeton ne peut ni terminer ni écraser la reprise.
    """
    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        require_claim(conn, claim)
        expected_source = report["source"]
        if (expected_source["id"] != claim.message_id
                or expected_source["conversation_id"] != claim.conversation_id):
            raise SourceChangedError("La source ne correspond pas à la tâche réservée.")
        source = verify_source_message(conn, expected_source)
        extracted_at = report["extracted_at"]
        if not isinstance(extracted_at, str) or not extracted_at.strip():
            raise ValueError("Date d'extraction obligatoire.")
        if not isinstance(report["candidates"], list):
            raise ValueError("Liste de candidats invalide.")
        inserted = 0
        partially_retracted = conn.execute(
            "SELECT 1 FROM memory_partial_retractions WHERE source_message_id = ?", (source["id"],),
        ).fetchone()
        for candidate in report["candidates"]:
            values = _candidate_values(candidate, claim, source, extracted_at)
            if not partially_retracted:
                if persist is None:
                    inserted += insert_candidate(conn, values).rowcount
                else:
                    inserted += persist(conn, source, values, candidate)
        if persist is not None and not partially_retracted:
            cursor = conn.execute("""
                UPDATE conversation_messages SET memory_scope = ?
                WHERE id = ? AND NOT EXISTS (SELECT 1 FROM memory_retractions WHERE source_message_id = ?)
            """, (report["memory_scope"], source["id"], source["id"]))
            if cursor.rowcount != 1:
                raise SourceChangedError("Source retirée pendant l’analyse.")
        # Le lot peut être volumineux : ne pas valider une réservation expirée
        # pendant les contrôles ou les insertions (elles seront annulées).
        require_claim(conn, claim)
        conn.execute("""
            UPDATE memory_extraction_jobs
            SET status = 'done', last_error = NULL, claim_token = NULL, lease_expires_at = NULL
            WHERE id = ?
        """, (claim.id,))
        return inserted


def get_candidates(db_path: str | Path) -> list[dict]:
    """Lecture explicite pour inspection ; aucune injection dans la conversation."""
    path = Path(db_path).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM memory_candidates ORDER BY id").fetchall()
        return [{**dict(row), "source_spans": json.loads(row["source_spans"])} for row in rows]
