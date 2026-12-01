"""Prévisualisation sans écriture, depuis une source SQLite explicitement choisie."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.evaluation.extraction import ExtractionReport, extract_declarations_with_report
from app.memory.sources import SourceChangedError, content_digest, read_source_message


def _read_message(db_path: Path, source_message_id: int) -> dict:
    # Pas de création de fichier ni d'initialisation/migration de schéma.
    path = db_path.resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only = ON")
        return read_source_message(conn, source_message_id)


def preview_message_extraction(
    *,
    db_path: Path,
    conversation_id: int,
    source_message_id: int,
    model: str,
    responder,
) -> dict:
    """Produit un rapport non persisté à partir d'un message utilisateur.

    Le chemin et le responder sont obligatoires : aucun accès implicite à la
    base personnelle ni à Ollama. La démonstration injecte une réponse fictive.
    La source est relue après l'extraction ; une future écriture devra encore
    vérifier cette source dans sa propre transaction.
    """
    for identifier in (conversation_id, source_message_id):
        if type(identifier) is not int or identifier < 1:
            raise ValueError("Identifiants de conversation et de message invalides.")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("Modèle obligatoire.")
    if not callable(responder):
        raise ValueError("Un responder explicite est obligatoire pour la simulation.")

    path = Path(db_path)
    source = _read_message(path, source_message_id)
    if source["conversation_id"] != conversation_id:
        raise ValueError("Le message n'appartient pas à cette conversation.")
    if source["role"] != "user":
        raise ValueError("Seul un message utilisateur peut être analysé.")

    # La finalisation revérifie ce statut si un retrait survient pendant l'analyse.
    from app.memory.preferences import parse_correction

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        tables = {row[0] for row in conn.execute("""
            SELECT name FROM sqlite_master
            WHERE type = 'table' AND name IN ('memory_retractions', 'memory_partial_retractions')
        """)}
        retracted = any(
            table in tables and conn.execute(
                f"SELECT 1 FROM {table} WHERE source_message_id = ?", (source_message_id,),
            ).fetchone()
            for table in ("memory_retractions", "memory_partial_retractions")
        )
    if retracted or parse_correction(source["content"]):
        extraction = ExtractionReport([], [], [])
    else:
        extraction = extract_declarations_with_report(
            user_text=source["content"],
            source_message_id=source["id"],
            model=model,
            responder=responder,
        )

    try:
        current_source = _read_message(path, source_message_id)
    except (LookupError, OSError, sqlite3.Error) as error:
        raise SourceChangedError("La source est devenue indisponible pendant l'analyse.") from error
    if current_source != source:
        raise SourceChangedError("La source a changé pendant l'analyse.")

    digest = content_digest(source["content"])
    extracted_at = datetime.now(timezone.utc).isoformat()
    candidates = [
        {
            **candidate,
            "source_conversation_id": source["conversation_id"],
            "source_role": source["role"],
            "source_created_at": source["created_at"],
            "source_content_sha256": digest,
            "extracted_at": extracted_at,
        }
        for candidate in extraction.candidates
    ]
    return {
        "mode": "simulation",
        "extracted_at": extracted_at,
        "source": {**source, "content_sha256": digest},
        "proposed_quotes": extraction.proposed_quotes,
        "rejected_quotes": extraction.rejected_quotes,
        "candidates": candidates,
    }
