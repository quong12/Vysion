
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.memory import database


def now():
    return datetime.now(timezone.utc).isoformat()


def initialize_conversations(
    *, db_path: str | Path | None = None, enable_extraction: bool = False,
):
    """Prépare le stockage ; l'opt-in installe uniquement la file V0.6.

    L'installation est persistante et concerne les futurs messages utilisateur
    de cette base. False ne désinstalle pas un déclencheur déjà présent.
    Aucun traitement, import d'historique ni appel modèle n'est lancé ici.
    """
    if type(enable_extraction) is not bool:
        raise ValueError("L'opt-in d'extraction doit être un booléen.")
    if enable_extraction and db_path is None:
        raise ValueError("Un chemin explicite est obligatoire pour activer la file.")
    path = database.require_database_path(db_path)
    database.initialize_database(db_path=path)

    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")

        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL
                )
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id INTEGER NOT NULL,
                    role TEXT NOT NULL
                        CHECK (role IN ('user', 'assistant')),
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    done_reason TEXT,
                    eval_count INTEGER,
                    source_message_id INTEGER,
                    memory_candidate_ids TEXT,
                    preference_options TEXT,

                    FOREIGN KEY (conversation_id)
                        REFERENCES conversations(id)
                )
            """)
            metadata = {
                "done_reason": "TEXT", "eval_count": "INTEGER", "source_message_id": "INTEGER",
                "memory_candidate_ids": "TEXT", "preference_options": "TEXT",
                "memory_events": "TEXT", "reply_context": "TEXT", "reply_kind": "TEXT",
                "memory_scope": "TEXT",
            }
            columns = {row[1] for row in conn.execute("PRAGMA table_info(conversation_messages)")}
            if not metadata.keys() <= columns:
                conn.execute("BEGIN IMMEDIATE")
                columns = {row[1] for row in conn.execute("PRAGMA table_info(conversation_messages)")}
                for column, definition in metadata.items():
                    if column not in columns:
                        conn.execute(f"ALTER TABLE conversation_messages ADD COLUMN {column} {definition}")

            conn.execute("""
                CREATE INDEX IF NOT EXISTS
                idx_conversation_messages
                ON conversation_messages(conversation_id, id)
            """)

    if enable_extraction:
        from app.memory.worker import initialize_worker

        initialize_worker(path)


def create_conversation(*, db_path: str | Path | None = None):
    """Démarre une nouvelle conversation."""

    path = database.require_database_path(db_path)
    initialize_conversations(db_path=path)

    with closing(sqlite3.connect(path)) as conn:
        with conn:
            cursor = conn.execute(
                "INSERT INTO conversations (created_at) VALUES (?)",
                (now(),)
            )
            return cursor.lastrowid


def delete_conversation(conversation_id: int, *, db_path: str | Path) -> bool:
    """Supprime les messages et leur conversation dans la même transaction."""
    from app.memory.jobs import connect_existing

    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM conversation_messages WHERE conversation_id = ?", (conversation_id,))
        return conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,)).rowcount == 1


def _insert_message(
    conn, conversation_id, role, content, *, done_reason=None, eval_count=None,
    source_message_id=None, memory_candidate_ids=(), reply_context=None, reply_kind=None,
):
    references = json.dumps(list(dict.fromkeys(memory_candidate_ids))) if memory_candidate_ids else None
    cursor = conn.execute("""
        INSERT INTO conversation_messages
        (conversation_id, role, content, created_at, done_reason, eval_count, source_message_id,
         memory_candidate_ids, reply_context, reply_kind)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (conversation_id, role, content, now(), done_reason, eval_count, source_message_id, references,
          json.dumps(reply_context) if reply_context is not None else None, reply_kind))
    return cursor.lastrowid


def add_message(
    conversation_id, role, content, *, db_path: str | Path | None = None,
    capture_preferences: bool = False, done_reason=None, eval_count=None, source_message_id=None,
    memory_candidate_ids=(), reply_context=None, reply_kind=None,
):
    """Enregistre un message et, si demandé, applique sa déclaration locale."""
    if role not in ("user", "assistant"):
        raise ValueError("Rôle invalide.")

    if not isinstance(content, str) or not content.strip():
        raise ValueError("Message vide.")

    path = database.require_database_path(db_path)
    initialize_conversations(db_path=path)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        message_id = _insert_message(
            conn, conversation_id, role, content,
            done_reason=done_reason, eval_count=eval_count, source_message_id=source_message_id,
            memory_candidate_ids=memory_candidate_ids, reply_context=reply_context, reply_kind=reply_kind,
        )
        if capture_preferences and role == "user":
            from app.memory.preferences import record_preference

            record_preference(conn, message_id)
        return message_id


def add_chat_turn(conversation_id, content, *, db_path, extraction_model=None):
    """Écrit la demande, son effet mémoire et sa confirmation dans le même commit."""
    from app.memory.jobs import connect_existing
    from app.memory.preference_language import is_memory_reference_request
    from app.memory.preferences import memory_scope, record_preference
    from app.memory.sources import read_source_message

    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if extraction_model is not None:
            from app.memory.contextual_memory import enqueue_contextual

            message_id = _insert_message(conn, conversation_id, "user", content)
            scope = memory_scope(conn, read_source_message(conn, message_id))
            conn.execute("UPDATE conversation_messages SET memory_events = '[]', memory_scope = ? WHERE id = ?",
                         (scope, message_id))
            if scope != "personal" or not is_memory_reference_request(content):
                enqueue_contextual(conn, message_id, conversation_id, extraction_model)
            return message_id, None
        # Ces déclencheurs sont propres à la connexion, donc au tour courant.
        conn.execute("CREATE TEMP TABLE turn_events (candidate_id, previous_status, status)")
        conn.execute("""
            CREATE TEMP TRIGGER record_turn_event AFTER UPDATE OF temporal_status ON main.memory_candidates
            WHEN old.temporal_status IS NOT new.temporal_status
            BEGIN
                INSERT INTO turn_events VALUES (new.id, old.temporal_status, new.temporal_status);
            END
        """)
        message_id = _insert_message(conn, conversation_id, "user", content)
        scope = memory_scope(conn, read_source_message(conn, message_id))
        answer, source_id = record_preference(conn, message_id, scope=scope)
        events = [dict(row) for row in conn.execute("SELECT * FROM turn_events ORDER BY rowid")]
        conn.execute("UPDATE conversation_messages SET memory_events = ?, memory_scope = ? WHERE id = ?",
                     (json.dumps(events), scope, message_id))
        if answer is not None:
            references = conn.execute("""
                SELECT memory_candidate_ids FROM conversation_messages
                WHERE id = ? AND memory_candidate_ids IS NOT NULL
            """, (message_id,)).fetchone()
            _insert_message(
                conn, conversation_id, "assistant", answer, source_message_id=source_id,
                memory_candidate_ids=json.loads(references["memory_candidate_ids"]) if references else (),
                reply_kind="application",
            )
        return message_id, answer


def reset_memory_scope(conversation_id, *, db_path):
    """Ferme le cadre de fiction ou de citation sans génération ni capture."""
    from app.memory.jobs import connect_existing
    from app.memory.preferences import pending_memory_scope

    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        scope = pending_memory_scope(conn.execute("""
            SELECT content, memory_scope FROM conversation_messages
            WHERE conversation_id = ? AND role = 'user' ORDER BY id DESC
        """, (conversation_id,)))
        if scope == "personal":
            return
        if scope == "fiction":
            action, confirmation = "Quitter le mode fiction", "Mode fiction quitté."
        else:
            action, confirmation = "Annuler le mode citation", "Mode citation annulé."
        message_id = _insert_message(conn, conversation_id, "user", action)
        conn.execute("""
            UPDATE conversation_messages SET memory_events = '[]', memory_scope = 'personal' WHERE id = ?
        """, (message_id,))
        _insert_message(conn, conversation_id, "assistant", confirmation, reply_kind="application")


def list_conversations(*, db_path: str | Path):
    """Liste les conversations récentes avec un aperçu du premier message."""
    initialize_conversations(db_path=db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""
            SELECT c.id, c.created_at,
                (SELECT substr(m.content, 1, 80) FROM conversation_messages m
                 WHERE m.conversation_id = c.id AND m.role = 'user'
                 ORDER BY m.id LIMIT 1) AS title,
                COALESCE((SELECT MAX(m.created_at) FROM conversation_messages m
                          WHERE m.conversation_id = c.id), c.created_at) AS updated_at
            FROM conversations c
            ORDER BY updated_at DESC, c.id DESC
        """).fetchall()
        return [dict(row) for row in rows]


def conversation_exists(conversation_id: int, *, db_path: str | Path) -> bool:
    initialize_conversations(db_path=db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute(
            "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,),
        ).fetchone() is not None


def get_messages(conversation_id, *, db_path: str | Path | None = None):
    """Retrouve l'historique complet d'une conversation."""

    path = database.require_database_path(db_path)
    initialize_conversations(db_path=path)

    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row

        has_retractions = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'memory_retractions'"
        ).fetchone()
        has_temporal = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'memory_partial_retractions'"
        ).fetchone()
        linked_revoked = " OR candidate.temporal_status = 'retracted'" if has_temporal else ""
        partial_retraction = """
            OR EXISTS (
                SELECT 1 FROM memory_partial_retractions
                WHERE source_message_id = m.id OR (source_message_id = source.id AND m.memory_candidate_ids IS NULL)
            )
            OR EXISTS (
                SELECT 1 FROM json_each(m.memory_candidate_ids) AS linked
                JOIN memory_candidates AS extracted ON extracted.id = linked.value
                JOIN memory_partial_retractions AS partial ON partial.source_message_id = extracted.source_message_id
                WHERE extracted.preference_topic IS NULL AND extracted.pipeline_version <> '0.14'
            )
        """ if has_temporal else ""
        retraction_columns = f"""
            , CASE WHEN (m.source_message_id IS NOT NULL AND source.id IS NULL) OR EXISTS (
                SELECT 1 FROM memory_retractions WHERE source_message_id IN (m.id, source.id)
            ) OR EXISTS (
                SELECT 1 FROM json_each(m.memory_candidate_ids) AS linked
                LEFT JOIN memory_candidates AS candidate ON candidate.id = linked.value
                LEFT JOIN memory_retractions AS revoked ON revoked.source_message_id = candidate.source_message_id
                WHERE candidate.id IS NULL OR revoked.source_message_id IS NOT NULL {linked_revoked}
            ) {partial_retraction} THEN 1 END AS memory_retracted
            , CASE WHEN EXISTS (
                SELECT 1 FROM memory_retractions WHERE correction_message_id IN (m.id, source.id)
            ) THEN 1 END AS memory_correction
        """ if has_retractions else ""
        temporal_columns = """
            , CASE WHEN EXISTS (
                SELECT 1 FROM memory_candidates AS fact
                WHERE fact.temporal_status IS NOT NULL
                  AND (fact.source_message_id = m.id
                       OR (m.memory_candidate_ids IS NULL AND fact.source_message_id = source.id)
                       OR fact.id IN (SELECT value FROM json_each(m.memory_candidate_ids)))
                  AND ((fact.temporal_status <> 'current' AND NOT (
                      m.reply_kind IS 'model' AND fact.temporal_status IN ('historical', 'corroborated')
                  )) OR EXISTS (
                      SELECT 1 FROM memory_candidates AS disputed
                      WHERE disputed.preference_topic = fact.preference_topic AND disputed.temporal_status = 'conflicted'
                  ))
            ) OR EXISTS (
                SELECT 1 FROM memory_candidates WHERE temporal_correction_id IN (m.id, source.id)
            ) THEN 1 END AS memory_excluded_from_context
            , CASE WHEN m.role = 'assistant' AND json_array_length(m.memory_candidate_ids) > 1 THEN (
                SELECT json_group_array(json_object(
                    'source_message_id', candidate.source_message_id,
                    'source_conversation_id', candidate.source_conversation_id,
                    'candidate_id', candidate.id
                ))
                FROM json_each(m.memory_candidate_ids) AS linked
                JOIN memory_candidates AS candidate ON candidate.id = linked.value
                JOIN conversation_messages AS cited ON cited.id = candidate.source_message_id AND cited.role = 'user'
                LEFT JOIN memory_retractions AS revoked ON revoked.source_message_id = candidate.source_message_id
                LEFT JOIN memory_partial_retractions AS partial ON partial.source_message_id = candidate.source_message_id
                WHERE candidate.temporal_status IS NOT 'retracted' AND revoked.source_message_id IS NULL
                  AND (partial.source_message_id IS NULL OR candidate.preference_topic IS NOT NULL OR candidate.pipeline_version = '0.14')
            ) END AS memory_sources
        """ if has_temporal else ""
        # Une préférence historique ne compromet pas les réponses qui l'ont vue.
        # Les sources retirées ou disparues restent bloquées, même indirectement.
        reply_columns = """
            , CASE WHEN EXISTS (
                SELECT 1 FROM json_each(m.reply_context, '$.source_message_ids') AS dependency
                LEFT JOIN conversation_messages AS original ON original.id = dependency.value
                WHERE original.id IS NULL OR EXISTS (
                    SELECT 1 FROM memory_retractions WHERE original.id IN (source_message_id, correction_message_id)
                ) OR EXISTS (
                    SELECT 1 FROM memory_partial_retractions WHERE source_message_id = original.id
                ) OR EXISTS (
                    SELECT 1 FROM memory_candidates AS fact
                    WHERE fact.source_message_id = original.id AND fact.temporal_status IS NOT NULL
                      AND (fact.temporal_status NOT IN ('current', 'corroborated', 'historical') OR EXISTS (
                          SELECT 1 FROM memory_candidates AS disputed
                          WHERE disputed.preference_topic = fact.preference_topic AND disputed.temporal_status = 'conflicted'
                      ))
                ) OR EXISTS (
                    SELECT 1 FROM memory_candidates WHERE temporal_correction_id = original.id
                )
            ) OR EXISTS (
                SELECT 1 FROM json_each(m.reply_context, '$.candidate_ids') AS dependency
                LEFT JOIN memory_candidates AS fact ON fact.id = dependency.value
                LEFT JOIN memory_retractions AS revoked ON revoked.source_message_id = fact.source_message_id
                LEFT JOIN memory_partial_retractions AS partial ON partial.source_message_id = fact.source_message_id
                WHERE fact.id IS NULL OR revoked.source_message_id IS NOT NULL
                   OR (partial.source_message_id IS NOT NULL AND fact.preference_topic IS NULL AND fact.pipeline_version <> '0.14')
                   OR fact.temporal_status NOT IN ('current', 'corroborated', 'historical')
                   OR EXISTS (
                       SELECT 1 FROM memory_candidates AS disputed
                       WHERE disputed.preference_topic = fact.preference_topic AND disputed.temporal_status = 'conflicted'
                   )
            ) THEN 1 END AS reply_context_invalid
        """ if has_temporal else ""
        rows = conn.execute(f"""
            SELECT m.id, m.role, m.content, m.created_at, m.done_reason, m.eval_count, m.preference_options,
                   m.memory_events, m.reply_context, m.reply_kind, m.memory_candidate_ids, m.memory_scope,
                   m.source_message_id AS referenced_source_id,
                   source.id AS source_message_id, source.conversation_id AS source_conversation_id
                   {retraction_columns} {temporal_columns} {reply_columns}
            FROM conversation_messages AS m
            LEFT JOIN conversation_messages AS source ON source.id = m.source_message_id AND source.role = 'user'
            WHERE m.conversation_id = ?
            ORDER BY m.id
        """, (conversation_id,)).fetchall()

        messages = [{key: row[key] for key in row.keys() if row[key] is not None} for row in rows]
        for message in messages:
            if message.pop("reply_context_invalid", False):
                message["memory_excluded_from_context"] = 1
            if message.get("memory_retracted") or message.get("memory_correction"):
                message.pop("memory_excluded_from_context", None)
            for field in ("memory_sources", "preference_options", "memory_events", "reply_context", "memory_candidate_ids"):
                if field in message:
                    message[field] = json.loads(message[field])
            if message.pop("referenced_source_id", None) and "source_message_id" not in message:
                message["memory_excluded_from_context"] = 1
        return messages


def extend_answer(db_path, conversation_id, original, content, *, done_reason, eval_count, reply_context) -> bool:
    """Écrit une suite seulement si la réponse visée est toujours la dernière."""
    with closing(sqlite3.connect(db_path)) as conn, conn:
        changed = conn.execute("""
            UPDATE conversation_messages SET content = ?, done_reason = ?, eval_count = ?, reply_context = ?
            WHERE id = ? AND conversation_id = ? AND role = 'assistant' AND done_reason = 'length'
                AND content = ? AND id = (SELECT MAX(id) FROM conversation_messages WHERE conversation_id = ?)
        """, (content, done_reason, eval_count, json.dumps(reply_context), original["id"], conversation_id,
              original["content"], conversation_id))
        return changed.rowcount == 1
