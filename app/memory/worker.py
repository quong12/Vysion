"""Traitement explicite et borné ; aucun démarrage implicite ni modèle par défaut."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from pydantic import ValidationError

from app.conversation.context import NUM_CTX, TEMPLATE_RESERVE, message_cost
from app.conversation.store import get_messages, now
from app.memory.assertion_proposals import (
    EXTRACTION_OUTPUT_TOKENS, EXTRACTION_PROMPT, PROPOSAL_VERSION, ExtractionDiagnostic, extraction_input,
    validate_contextual,
)
from app.memory.contextual_memory import CONTEXTUAL_QUERY, _verified, persist_contextual

from app.memory.candidates import complete_job, initialize_candidates
from app.memory.jobs import CONTEXTUAL_PIPELINE, LostClaimError, claim_next_job, connect_existing, fail_job, initialize_jobs
from app.memory.preference_language import is_memory_reference_request
from app.memory.sources import content_digest, read_source_message
from app.memory.preview import SourceChangedError, preview_message_extraction


def initialize_worker(db_path: str | Path, *, enqueue_user_messages: bool = True) -> None:
    """Prépare uniquement le schéma d'une base existante explicitement choisie."""
    initialize_jobs(db_path, enqueue_user_messages=enqueue_user_messages)
    initialize_candidates(db_path)


def process_next_job(
    *, db_path: str | Path, model: str, responder, lease_seconds: float = 300,
) -> dict | None:
    """Traite une tentative ; None signifie qu'aucun travail compatible n'est prêt.

    L'appelant doit fournir le responder. Les tests et la démo en injectent un
    fictif ; aucun repli vers Ollama. Les erreurs stockées sont des codes fixes.
    Une interruption du processus laisse la réservation expirer pour la reprise.
    """
    if not callable(responder):
        raise ValueError("Un responder explicite est obligatoire.")
    claim = claim_next_job(db_path, model=model, lease_seconds=lease_seconds)
    if claim is None:
        return None
    try:
        report = preview_message_extraction(
            db_path=Path(db_path), conversation_id=claim.conversation_id,
            source_message_id=claim.message_id, model=claim.extractor_model, responder=responder,
        )
        inserted = complete_job(db_path, claim, report)
        return {"job_id": claim.id, "status": "done", "candidate_count": inserted}
    except LostClaimError:
        return {"job_id": claim.id, "status": "lost", "candidate_count": 0}
    except Exception as error:
        if isinstance(error, SourceChangedError):
            code = "source_changed"
        elif isinstance(error, LookupError):
            code = "source_missing"
        else:
            code = "extraction_failed"
        try:
            status = fail_job(db_path, claim, error_code=code)
        except LostClaimError:
            status = "lost"
        return {"job_id": claim.id, "status": status, "candidate_count": 0}


def process_pending_jobs(
    *, db_path: str | Path, model: str, responder, limit: int = 100, lease_seconds: float = 300,
) -> list[dict]:
    """Lot fini de tentatives (reprises comprises), à invoquer explicitement."""
    if type(limit) is not int or limit < 1:
        raise ValueError("Limite de traitement invalide.")
    results = []
    for _ in range(limit):
        result = process_next_job(
            db_path=db_path, model=model, responder=responder, lease_seconds=lease_seconds,
        )
        if result is None:
            break
        results.append(result)
    return results



def _contextual_request(db_path, claim):
    history = [message for message in get_messages(claim.conversation_id, db_path=db_path)
               if message["id"] <= claim.message_id]
    if not history or history[-1]["id"] != claim.message_id:
        raise LookupError("Message introuvable.")
    message = history[-1]
    if message.get("memory_retracted") or message.get("memory_excluded_from_context"):
        raise SourceChangedError("Source retirée.")
    previous = [entry for entry in history[:-1] if entry["role"] == "user"
                and not any(entry.get(key) for key in (
                    "memory_retracted", "memory_correction", "memory_excluded_from_context",
                ))][-4:]
    previous_scope = previous[-1].get("memory_scope") if previous else None
    hint = message.get("memory_scope") or "personal"
    persisted = previous_scope in {"fiction", "reported_next", "reported"}
    scope = previous_scope if persisted else hint
    message = {**message, "memory_scope": scope, "inherited_scope": persisted}
    context = extraction_input(message, previous)
    context["source_message_id"] = message["id"]
    context["scope_hint_current"] = hint
    context["previous"] = [{**entry, "source_message_id": source["id"], "scope": source.get("memory_scope")}
                           for entry, source in zip(context["previous"], previous)]
    identifiers = {entry["id"] for entry in previous}
    referenced = {
        candidate_id for entry in history[-9:-1]
        if not any(entry.get(key) for key in ("memory_retracted", "memory_correction", "memory_excluded_from_context"))
        for candidate_id in entry.get("reply_context", {}).get("injected_candidate_ids", ())
    }
    explicit = {int(item) for item in re.findall(r"(?<!\w)#([1-9][0-9]{0,17})\b", message["content"])}
    with closing(connect_existing(db_path, read_only=True)) as conn, conn:
        conn.execute("BEGIN")
        source = read_source_message(conn, message["id"])
        if source["content"] != message["content"] or source["created_at"] != message["created_at"]:
            raise SourceChangedError("Le message a changé avant l’analyse.")
        source["content_sha256"] = content_digest(source["content"])
        references = {}
        if identifiers or referenced or explicit:
            rows = conn.execute(CONTEXTUAL_QUERY + """
                WHERE c.temporal_status IN ('current', 'conflicted') AND r.status = 'approved'
                  AND revoked.source_message_id IS NULL
                  AND (c.id IN (SELECT value FROM json_each(?))
                       OR c.source_message_id IN (SELECT value FROM json_each(?)))
                ORDER BY c.id DESC LIMIT 12
            """, (json.dumps(sorted(explicit | referenced)), json.dumps(sorted(identifiers))))
            matches = list(_verified(conn, rows))
            for entry in matches:
                if entry["id"] in explicit or (
                    not explicit and sum(other["predicate"] == entry["predicate"] for other in matches) == 1
                ):
                    references[entry["id"]] = entry
    context["referents"] = [
        {key: entry[key] for key in ("id", "predicate", "object", "valid_on", "date_precision", "status")}
        for entry in references.values()
    ]
    return source, message, context, references


def process_contextual_job(*, db_path, model, responder, lease_seconds=300, retry_job_id=None):
    """Traite une seule tentative explicite avec le modèle déjà choisi pour le chat."""
    claim = claim_next_job(
        db_path, model=model, lease_seconds=lease_seconds, pipeline_version=CONTEXTUAL_PIPELINE,
        extractor_version=PROPOSAL_VERSION, retry_job_id=retry_job_id,
    )
    if claim is None:
        return None
    stage = "extraction_failed"
    try:
        source, message, context, references = _contextual_request(db_path, claim)
        messages = [
            {"role": "system", "content": EXTRACTION_PROMPT},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False, separators=(",", ":"))},
        ]
        if message["memory_scope"] == "personal" and is_memory_reference_request(message["content"]):
            scope, proposals = "personal", []
        else:
            if retry_job_id is not None:
                messages[0]["content"] += "\nVérifie que le JSON est complet et recopie exactement la clause cible."
            if sum(map(message_cost, messages)) + EXTRACTION_OUTPUT_TOKENS + TEMPLATE_RESERVE > NUM_CTX:
                raise ExtractionDiagnostic("input_too_long")
            payload = responder(messages, claim.extractor_model)
            scope, proposals = validate_contextual(payload, message, references)
        if message["memory_scope"] in {"fiction_turn", "hypothetical"}:
            proposals = []
        extracted_at = now()
        candidates = []
        for item in proposals:
            target = references.get(item.target_id)
            candidates.append({
                "source_message_id": source["id"], "source_conversation_id": source["conversation_id"],
                "source_role": "user", "source_created_at": source["created_at"],
                "source_content_sha256": source["content_sha256"], "content": item.quote,
                "source_spans": [{"start": item.start, "end": item.end}],
                "extractor_model": claim.extractor_model, "extractor_version": claim.extractor_version,
                "extracted_at": extracted_at, "memory_type": "declaration", "status": "unverified",
                "interpretation": item.model_dump(),
                "target_version": [target["revision"], "current" if target["status"] == "approved"
                                   else target["status"]] if target else None,
            })
        report = {
            "source": source, "extracted_at": extracted_at, "candidates": candidates, "memory_scope": scope,
        }
        count = complete_job(db_path, claim, report, persist=persist_contextual)
        return {"job_id": claim.id, "status": "done", "candidate_count": count}
    except LostClaimError:
        return {"job_id": claim.id, "status": "lost", "candidate_count": 0}
    except Exception as error:
        if isinstance(error, ExtractionDiagnostic):
            stage = error.code
        elif isinstance(error, ValidationError):
            stage = "schema_invalid"
        elif isinstance(error, SourceChangedError):
            stage = "source_changed"
        elif isinstance(error, LookupError):
            stage = "source_missing"
        elif isinstance(error, sqlite3.Error):
            stage = "storage_error"
        try:
            status = fail_job(db_path, claim, error_code=stage)
        except LostClaimError:
            status = "lost"
        return {"job_id": claim.id, "status": status, "candidate_count": 0, "diagnostic": stage}
