
import json
import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from time import time
from uuid import uuid4

from app.evaluation.extraction import EXTRACTOR_VERSION


PIPELINE_VERSION = "0.6"
CONTEXTUAL_PIPELINE = "0.14"
CONTEXTUAL_RETRY_ERRORS = (
    "invalid_interpretation", "extraction_failed", "ollama_timeout", "ollama_unavailable",
    "ollama_format_unsupported", "ollama_response_invalid", "output_truncated", "output_incomplete",
    "output_too_large", "json_invalid", "schema_invalid", "source_evidence_invalid", "date_invalid", "context_invalid",
)
CONTEXTUAL_TERMINAL_ERRORS = (*CONTEXTUAL_RETRY_ERRORS, "source_changed", "source_missing", "input_too_long")


class LostClaimError(RuntimeError):
    """La réservation a expiré, disparu ou été reprise par un autre worker."""


@dataclass(frozen=True)
class JobClaim:
    id: int
    message_id: int
    conversation_id: int
    pipeline_version: str
    attempts: int
    claim_token: str
    lease_expires_at: float
    extractor_model: str
    extractor_version: str


def connect_existing(db_path: str | Path, *, read_only: bool = False) -> sqlite3.Connection:
    """Connexion explicite, sans création implicite de base personnelle."""
    path = Path(db_path).resolve(strict=True)
    mode = "ro" if read_only else "rw"
    conn = sqlite3.connect(path.as_uri() + f"?mode={mode}", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if not read_only:
        conn.execute("PRAGMA secure_delete = ON")
    return conn


def initialize_jobs(db_path: str | Path, *, enqueue_user_messages: bool = True) -> None:
    """Installe la file d'analyse sur une base existante."""

    path = Path(db_path)

    if not path.is_file():
        raise FileNotFoundError(
            f"Base de données introuvable : {path}"
        )

    with closing(connect_existing(path)) as conn:

        exists = conn.execute("""
            SELECT 1 FROM sqlite_master
            WHERE type = 'table'
            AND name = 'conversation_messages'
        """).fetchone()

        if exists is None:
            raise ValueError(
                "La table des messages n'existe pas."
            )

        with conn:
            # Inclure aussi le DDL dans la transaction de migration.
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS memory_extraction_jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id INTEGER NOT NULL,
                    conversation_id INTEGER NOT NULL,
                    pipeline_version TEXT NOT NULL DEFAULT '0.6',
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (
                            status IN (
                                'pending',
                                'running',
                                'done',
                                'failed'
                            )
                        ),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    created_at TEXT NOT NULL
                        DEFAULT CURRENT_TIMESTAMP,

                    FOREIGN KEY (message_id)
                        REFERENCES conversation_messages(id)
                        ON DELETE CASCADE,

                    FOREIGN KEY (conversation_id)
                        REFERENCES conversations(id),

                    UNIQUE (message_id, pipeline_version)
                )
            """)

            # Migration additive de la file existante : garder les identifiants,
            # statuts, tentatives et la contrainte d'unicité déjà en place.
            columns = {row[1] for row in conn.execute("PRAGMA table_info(memory_extraction_jobs)")}
            additions = {
                "max_attempts": "INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts > 0)",
                "claim_token": "TEXT",
                "lease_expires_at": "REAL",
                "extractor_model": "TEXT",
                "extractor_version": "TEXT",
            }
            for name, definition in additions.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE memory_extraction_jobs ADD COLUMN {name} {definition}")

            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_memory_jobs_status
                ON memory_extraction_jobs(status, id)
            """)

            if not enqueue_user_messages:
                return
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS
                memory_enqueue_user_message

                AFTER INSERT ON conversation_messages

                WHEN NEW.role = 'user'

                BEGIN
                    INSERT OR IGNORE INTO memory_extraction_jobs
                    (
                        message_id,
                        conversation_id,
                        pipeline_version
                    )
                    VALUES (
                        NEW.id,
                        NEW.conversation_id,
                        '0.6'
                    );
                END
            """)


def get_jobs(db_path: str | Path) -> list[dict]:
    """Consulte les tâches sans démarrer d'analyse."""

    path = Path(db_path)

    if not path.is_file():
        raise FileNotFoundError(
            f"Base de données introuvable : {path}"
        )

    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row

        rows = conn.execute("""
            SELECT
                id,
                message_id,
                conversation_id,
                pipeline_version,
                status,
                attempts,
                last_error,
                created_at,
                max_attempts,
                claim_token,
                lease_expires_at,
                extractor_model,
                extractor_version

            FROM memory_extraction_jobs
            ORDER BY id
        """).fetchall()

        return [dict(row) for row in rows]


def claim_next_job(
    db_path: str | Path, *, model: str, lease_seconds: float = 300,
    pipeline_version: str | None = None, extractor_version: str | None = None, retry_job_id: int | None = None,
) -> JobClaim | None:
    """Réserve atomiquement une tâche, avec reprise des réservations expirées.

    Une tentative est consommée dès la réservation, même en cas de crash.
    Le modèle et la version d'extracteur restent fixés entre les reprises.
    Le délai doit couvrir l'appel au modèle et la persistance des résultats.
    """
    if not isinstance(model, str) or not model.strip():
        raise ValueError("Modèle obligatoire.")
    if (type(lease_seconds) not in (int, float)
            or not math.isfinite(lease_seconds) or lease_seconds <= 0):
        raise ValueError("Durée de réservation invalide.")

    if pipeline_version is None:
        pipeline_version = PIPELINE_VERSION
    if extractor_version is None:
        extractor_version = EXTRACTOR_VERSION
    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        now = time()
        conn.execute("""
            UPDATE memory_extraction_jobs
            SET status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'pending' END,
                claim_token = NULL, lease_expires_at = NULL, last_error = 'lease_expired'
            WHERE status = 'running' AND pipeline_version = ?
                AND (lease_expires_at IS NULL OR lease_expires_at <= ?)
        """, (pipeline_version, now))
        conn.execute("""
            UPDATE memory_extraction_jobs
            SET status = 'failed', last_error = COALESCE(last_error, 'attempt_limit')
            WHERE status = 'pending' AND attempts >= max_attempts AND pipeline_version = ?
        """, (pipeline_version,))
        row = conn.execute("""
            SELECT job.* FROM memory_extraction_jobs AS job
            WHERE job.attempts < job.max_attempts AND job.pipeline_version = :pipeline
                AND ((:retry IS NULL AND job.status = 'pending') OR (
                    :retry = job.id AND job.pipeline_version = :contextual AND job.status = 'failed'
                    AND job.last_error IN (SELECT value FROM json_each(:retry_errors))
                ))
                AND (job.extractor_model IS NULL OR job.extractor_model = :model)
                AND (job.extractor_version IS NULL OR job.extractor_version = :extractor)
                AND (job.pipeline_version <> :contextual OR NOT EXISTS (
                    SELECT 1 FROM memory_extraction_jobs AS prior
                    WHERE prior.pipeline_version = job.pipeline_version
                      AND prior.conversation_id = job.conversation_id
                      AND ((prior.message_id < job.message_id AND prior.status IN ('pending', 'running'))
                           OR (prior.message_id > job.message_id AND prior.status = 'running'))
                ))
            ORDER BY job.id LIMIT 1
        """, {
            "pipeline": pipeline_version, "retry": retry_job_id, "retry_errors": json.dumps(CONTEXTUAL_RETRY_ERRORS),
            "model": model, "extractor": extractor_version, "contextual": CONTEXTUAL_PIPELINE,
        }).fetchone()
        if row is None:
            return None
        token = uuid4().hex
        expires = now + lease_seconds
        conn.execute("""
            UPDATE memory_extraction_jobs
            SET status = 'running', attempts = attempts + 1,
                claim_token = ?, lease_expires_at = ?,
                extractor_model = ?, extractor_version = ?
            WHERE id = ?
        """, (token, expires, model, extractor_version, row["id"]))
        return JobClaim(
            row["id"], row["message_id"], row["conversation_id"], row["pipeline_version"],
            row["attempts"] + 1, token, expires, model, extractor_version,
        )


def require_claim(conn: sqlite3.Connection, claim: JobClaim) -> sqlite3.Row:
    """À appeler sous BEGIN IMMEDIATE avant de finaliser une réservation."""
    row = conn.execute("SELECT * FROM memory_extraction_jobs WHERE id = ?", (claim.id,)).fetchone()
    fields = (
        "message_id", "conversation_id", "pipeline_version", "attempts",
        "claim_token", "lease_expires_at", "extractor_model", "extractor_version",
    )
    if (row is None or row["status"] != "running"
            or row["lease_expires_at"] is None or row["lease_expires_at"] <= time()
            or any(row[field] != getattr(claim, field) for field in fields)):
        raise LostClaimError("Cette réservation n'est plus active.")
    return row


def fail_job(db_path: str | Path, claim: JobClaim, *, error_code: str) -> str:
    """Libère une tentative en échec ; ne stocke jamais le texte d'une exception."""
    if error_code not in {*CONTEXTUAL_TERMINAL_ERRORS, "storage_error"}:
        raise ValueError("Code d'erreur invalide.")
    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = require_claim(conn, claim)
        terminal = CONTEXTUAL_TERMINAL_ERRORS if claim.pipeline_version == CONTEXTUAL_PIPELINE else ()
        status = "failed" if row["attempts"] >= row["max_attempts"] or error_code in terminal else "pending"
        conn.execute("""
            UPDATE memory_extraction_jobs
            SET status = ?, last_error = ?, claim_token = NULL, lease_expires_at = NULL
            WHERE id = ?
        """, (status, error_code, claim.id))
        return status
