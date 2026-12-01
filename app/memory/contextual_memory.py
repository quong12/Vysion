
"""Cycle de vie des assertions proposées par l'interprétation contextuelle."""

import json
from contextlib import closing

from app.conversation.context import estimate_tokens
from app.conversation.store import now
from app.memory.assertion_proposals import PROPOSAL_VERSION, normalized_text
from app.memory.assertions import assertion_search_query
from app.memory.candidates import insert_candidate
from app.memory.jobs import CONTEXTUAL_PIPELINE, CONTEXTUAL_RETRY_ERRORS, connect_existing
from app.memory.review import (
    REVIEW_QUERY, ReviewConflictError, _decode_review, _verify_provenance, write_review,
)
from app.memory.sources import SourceChangedError

CONTEXTUAL_QUERY = REVIEW_QUERY.replace(
    "SELECT c.*,", "SELECT c.*, a.predicate, a.object_json, a.modality, a.polarity, a.details_json,",
) + " JOIN memory_assertions AS a ON a.candidate_id = c.id AND a.details_json IS NOT NULL\n"


def initialize_contextual_schema(db_path) -> None:
    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if not _has_contextual_schema(conn):
            conn.execute("ALTER TABLE memory_assertions ADD COLUMN details_json TEXT CHECK (json_valid(details_json))")


def _has_contextual_schema(conn):
    return any(row["name"] == "details_json" for row in conn.execute("PRAGMA table_info(memory_assertions)"))


def enqueue_contextual(conn, message_id: int, conversation_id: int, model: str) -> None:
    conn.execute("""
        INSERT INTO memory_extraction_jobs
            (message_id, conversation_id, pipeline_version, extractor_model, extractor_version, max_attempts)
        VALUES (?, ?, ?, ?, ?, 2)
        ON CONFLICT(message_id, pipeline_version) DO NOTHING
    """, (message_id, conversation_id, CONTEXTUAL_PIPELINE, model, PROPOSAL_VERSION))


def contextual_jobs(db_path):
    with closing(connect_existing(db_path, read_only=True)) as conn:
        rows = conn.execute("""
            SELECT extractor_model, status, last_error, COUNT(*) AS count,
                   MIN(CASE WHEN status = 'failed' AND attempts < max_attempts
                                AND last_error IN (SELECT value FROM json_each(?))
                            THEN id END) AS retry_job_id
            FROM memory_extraction_jobs
            WHERE pipeline_version = ? AND status <> 'done'
            GROUP BY extractor_model, status, last_error
            ORDER BY extractor_model, status, last_error
        """, (_json(CONTEXTUAL_RETRY_ERRORS), CONTEXTUAL_PIPELINE))
        return [dict(row) for row in rows]


def _memory(conn, row):
    review = _decode_review(row)
    source_content = _verify_provenance(conn, review)
    details = json.loads(row["details_json"])
    return {
        "id": row["id"], "status": "proposed" if row["review_status"] == "pending" else row["review_status"],
        "revision": row["revision"], "predicate": row["predicate"], "object": json.loads(row["object_json"]),
        "subject": "self", "modality": row["modality"], "polarity": row["polarity"],
        "quote": row["content"], "source_content": source_content,
        "source_spans": review["source_spans"], "source_message_id": row["source_message_id"],
        "source_conversation_id": row["source_conversation_id"], "declared_at": row["source_created_at"],
        "valid_on": row["period_start"], "date_text": row["period_text"],
        "date_precision": details["precision"], "operation": details["operation"],
        "target_id": details["target_id"], "confidence": details["confidence"],
        "superseded_by": row["superseded_by"], "extractor_model": row["extractor_model"],
    }


def _verified(conn, rows):
    for row in rows:
        try:
            yield _memory(conn, row)
        except SourceChangedError:
            continue


def _lookup(conn, candidate_id):
    if not _has_contextual_schema(conn):
        raise LookupError("Proposition ou souvenir introuvable.")
    row = conn.execute(CONTEXTUAL_QUERY + " WHERE c.id = ?", (candidate_id,)).fetchone()
    if row is None:
        raise LookupError("Proposition ou souvenir introuvable.")
    return row, _memory(conn, row)


def contextual_memories(db_path, *, before=None):
    with closing(connect_existing(db_path, read_only=True)) as conn, conn:
        conn.execute("BEGIN")
        if not _has_contextual_schema(conn):
            return []
        rows = conn.execute(CONTEXTUAL_QUERY + """
            WHERE COALESCE(r.status, 'pending') <> 'rejected' AND (? IS NULL OR c.id < ?)
            ORDER BY c.id DESC LIMIT 30
        """, (before, before))
        return list(_verified(conn, rows))


def _model_memory(memory):
    # La valeur interprétée et la référence sont séparées de la citation exacte.
    return {
        "sujet": "utilisateur", "predicat": memory["predicate"], "valeur": memory["object"],
        "modalite": memory["modality"], "polarite": memory["polarity"], "statut": memory["status"],
        "date": memory["valid_on"], "precision": memory["date_precision"],
        "source_message_id": memory["source_message_id"],
    }


def recall_contextual(db_path, text, *, token_limit=640):
    """Profil compact complet si possible, recherche FTS5 pour un profil plus grand."""
    active = """
        c.temporal_status = 'current' AND r.status = 'approved'
        AND a.subject = 'self' AND a.modality = 'declared' AND a.polarity = 1
        AND revoked.source_message_id IS NULL
    """
    with closing(connect_existing(db_path, read_only=True)) as conn, conn:
        conn.execute("BEGIN")
        if not _has_contextual_schema(conn):
            return []
        small = list(_verified(conn, conn.execute(CONTEXTUAL_QUERY + f"""
            WHERE {active} ORDER BY c.id DESC LIMIT 17
        """)))
        items = [(memory["id"], _model_memory(memory)) for memory in small]
        if len(small) < 17 and sum(estimate_tokens(_json(data)) + 1 for _, data in items) <= token_limit:
            return items
        query = assertion_search_query(text)
        if not query:
            return []
        ranked = conn.execute(CONTEXTUAL_QUERY + f"""
            JOIN memory_assertions_fts ON memory_assertions_fts.rowid = a.candidate_id
            WHERE {active} AND memory_assertions_fts MATCH ?
            ORDER BY bm25(memory_assertions_fts), c.id DESC LIMIT 16
        """, (query,))
        return [(memory["id"], _model_memory(memory)) for memory in _verified(conn, ranked)]


def _json(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _signature(item):
    return _json([item["predicate"], normalized_text(item["object"]), item["valid_on"]])


def _same_assertion_rows(conn, signature):
    return conn.execute(CONTEXTUAL_QUERY + """
        WHERE json_extract(a.details_json, '$.signature') = ?
    """, (signature,)).fetchall()


def persist_contextual(conn, source, values, candidate) -> int:
    item = candidate["interpretation"]
    signature = _signature(item)
    action = item["operation"]
    if action == "declare":
        for row in _same_assertion_rows(conn, signature):
            retained = row["review_status"] in {"pending", "approved", "historical", "conflicted"}
            cutoff = json.loads(row["details_json"]).get("revoked_through", 0)
            if retained or source["id"] <= cutoff:
                return 0
    target_version = None
    if item["target_id"] is not None:
        row, target = _lookup(conn, item["target_id"])
        if target["status"] not in {"approved", "conflicted"} or (
            row["revision"], row["temporal_status"]
        ) != tuple(candidate["target_version"]):
            raise SourceChangedError("Le référent de la correction a changé.")
        target_version = [row["revision"], row["temporal_status"]]
    inserted = insert_candidate(conn, values)
    if inserted.rowcount != 1:
        return 0
    candidate_id = inserted.lastrowid
    details = {
        "precision": item["precision"], "operation": action, "target_id": item["target_id"],
        "target_version": target_version, "confidence": item["confidence"], "signature": signature,
    }
    conn.execute("""
        INSERT INTO memory_assertions (candidate_id, subject, predicate, object_json, polarity, modality,
                                       interpreter_version, search_text, details_json)
        VALUES (?, 'self', ?, ?, 1, 'declared', ?, ?, ?)
    """, (candidate_id, item["predicate"], _json(item["object"]), PROPOSAL_VERSION,
          " ".join((item["predicate"].replace(".", " "), item["object"], item["date_text"] or "",
                    item["quote"])), _json(details)))
    date = item["valid_on"]
    conn.execute("""
        UPDATE memory_candidates SET period_kind = ?, period_text = ?, period_start = ?, period_precision = ?
        WHERE id = ?
    """, ("at" if date else "vague" if item["date_text"] else None, item["date_text"], date,
          ("year" if len(date) == 4 else "day") if date else None, candidate_id))
    return 1


def _retract(conn, row, *, replacement_id=None, correction_source_id=None):
    signature = json.loads(row["details_json"])["signature"]
    cutoff = conn.execute("SELECT MAX(id) FROM conversation_messages").fetchone()[0]
    for matched in _same_assertion_rows(conn, signature):
        if matched["id"] == replacement_id or matched["review_status"] == "rejected":
            continue
        conn.execute("""
            UPDATE memory_candidates SET temporal_status = 'retracted', temporal_retracted_at = ?,
                temporal_correction_id = ?, superseded_by = ? WHERE id = ?
        """, (now(), correction_source_id, replacement_id, matched["id"]))
        conn.execute("""
            UPDATE memory_assertions SET details_json = json_set(details_json, '$.revoked_through', ?)
            WHERE candidate_id = ?
        """, (cutoff, matched["id"]))
        # Exclut aussi les autres tours qui avaient reçu une copie textuelle déjà présente.
        conn.execute("""
            INSERT OR IGNORE INTO memory_partial_retractions(source_message_id)
            SELECT id FROM conversation_messages
            WHERE role = 'user' AND id <= ? AND id IS NOT ? AND instr(content, ?) > 0
        """, (cutoff, correction_source_id, matched["content"]))


def review_contextual(db_path, candidate_id, revision, decision):
    """Une révision et ses changements de filiation, dans un seul commit."""
    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row, memory = _lookup(conn, candidate_id)
        if row["revision"] != revision:
            raise ReviewConflictError("La fiche a changé. Recharge les propositions.")
        if decision == "retract" and memory["status"] in {"approved", "historical", "conflicted"}:
            _retract(conn, row)
            status = "retracted"
        elif decision == "reject" and memory["status"] == "proposed":
            write_review(conn, candidate_id, revision, "rejected")
            status = "rejected"
        elif decision == "confirm" and memory["status"] == "proposed":
            status = _confirm(conn, row, memory)
        else:
            raise ReviewConflictError("Cette décision ne s’applique plus à la fiche.")
    return {"candidate_id": candidate_id, "status": status}


def _confirm(conn, row, memory):
    candidate_id = row["id"]
    details = json.loads(row["details_json"])
    action = details["operation"]
    status = "current"
    if action == "declare":
        for other in _same_assertion_rows(conn, details["signature"]):
            metadata = json.loads(other["details_json"])
            if other["id"] != candidate_id and (
                other["review_status"] in {"approved", "historical", "conflicted"}
                or row["source_message_id"] <= metadata.get("revoked_through", 0)
            ):
                raise ReviewConflictError("Ce souvenir est déjà connu ou a été retiré depuis la proposition.")
    else:
        try:
            target, previous = _lookup(conn, details["target_id"])
        except LookupError as error:
            raise ReviewConflictError("Le souvenir de référence a disparu.") from error
        if [target["revision"], target["temporal_status"]] != details["target_version"]:
            raise ReviewConflictError("Le souvenir de référence a changé. Reformule la correction.")
        if action == "correct":
            _retract(conn, target, replacement_id=candidate_id, correction_source_id=memory["source_message_id"])
        else:
            new_status = "historical" if action == "change" else "conflicted"
            if new_status == "conflicted":
                status = new_status
            conn.execute("""
                UPDATE memory_candidates SET temporal_status = ?, superseded_by = ? WHERE id = ?
            """, (new_status, candidate_id if action == "change" else None, previous["id"]))
    write_review(conn, candidate_id, row["revision"], "approved")
    conn.execute("UPDATE memory_candidates SET temporal_status = ? WHERE id = ?", (status, candidate_id))
    return "approved" if status == "current" else status
