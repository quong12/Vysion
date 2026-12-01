"""Démonstration V0.8 hors ligne sur une base fictive jetable."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from app.conversation.service import send_message
from app.conversation.store import create_conversation, initialize_conversations
from app.memory.review import (
    approve_candidate,
    edit_candidate,
    get_approved_memories,
    get_candidate_review,
    initialize_review,
    list_candidate_reviews,
    reject_candidate,
)
from app.memory.worker import process_next_job

QUOTE = "La serre de Nacre abrite des orchidées bleues."
ASIDE = "La serre est fermée cette nuit."
APPROVED_TEXT = "Dans le récit fictif, la serre de Nacre abrite des orchidées bleues."


def review_interactively(path: Path, candidate: dict) -> None:
    candidate_id = candidate["id"]
    revision = candidate["revision"]
    print(f'\nMessage source #{candidate["source_message_id"]} · {candidate["source_content"]}')
    print(f'Citation · {candidate["content"]}')
    print(f'Positions · {candidate["source_spans"]}')
    print(f'SHA-256 · {candidate["source_content_sha256"]}')
    if input("Modifier le libellé ? [o/N] ").strip().lower() == "o":
        edited = input("Libellé relu (Entrée pour conserver la citation) : ").strip()
        if edited:
            revision = edit_candidate(path, candidate_id, edited, expected_revision=revision)
            print(f"Brouillon · {edited}")
    decision = input("Approuver [a], rejeter [r] ou laisser en attente [Entrée] ? ").strip().lower()
    if decision == "a":
        approve_candidate(path, candidate_id, expected_revision=revision)
    elif decision == "r":
        reject_candidate(path, candidate_id, expected_revision=revision)


def run_demo(*, interactive: bool = False) -> dict:
    with TemporaryDirectory(prefix="doublenumerique-revision-") as directory:
        path = Path(directory) / "fiction.db"
        initialize_conversations(db_path=path, enable_extraction=True)
        original = create_conversation(db_path=path)
        send_message(
            original, f"{QUOTE} {ASIDE}", "conversation-simulee", db_path=path,
            responder=lambda messages, model: "D'accord, poursuivons ce récit fictif.",
        )
        result = process_next_job(
            db_path=path, model="extraction-simulee",
            responder=lambda messages, model: json.dumps({"quotes": [QUOTE, ASIDE]}),
        )

        # Installer la révision après l'extraction pour couvrir les bases V0.7.
        initialize_review(path)
        pending = list_candidate_reviews(path, source_conversation_id=original)
        for row in pending:
            candidate = get_candidate_review(path, row["id"])
            if interactive:
                review_interactively(path, candidate)
            elif candidate["content"] == QUOTE:
                revision = edit_candidate(path, candidate["id"], APPROVED_TEXT, expected_revision=candidate["revision"])
                approve_candidate(path, candidate["id"], expected_revision=revision)
            else:
                reject_candidate(path, candidate["id"], expected_revision=candidate["revision"])
        after_review = list_candidate_reviews(path, source_conversation_id=original)
        summary = {
            "version": "0.8", "mode": "interactive" if interactive else "simulation",
            "extraction_status": result["status"], "original_conversation_id": original,
            "initial_review_statuses": [row["review_status"] for row in pending],
            "final_review_statuses": {row["content"]: row["review_status"] for row in after_review},
        }
        approved_candidates = [row for row in after_review if row["review_status"] == "approved"]
        if not approved_candidates:
            return {**summary, "approved_memory": None, "later_answer": None}

        candidate = approved_candidates[0]
        candidate_id = candidate["id"]
        if interactive:
            print(f'\nSouvenir approuvé · {candidate["edited_content"] or candidate["content"]}')
            if input("Sélectionner ce souvenir pour la démonstration de rappel ? [o/N] ").strip().lower() != "o":
                return {**summary, "approved_memory": get_approved_memories(path, [candidate_id])[0], "later_answer": None}

        later = create_conversation(db_path=path)

        def recall_responder(messages, model):
            [memory] = json.loads(messages[-1]["content"])["souvenirs_approuves"]
            return f"Je retrouve cette déclaration relue. {memory['content']} (message source {memory['source_message_id']})"

        answer = send_message(
            later, "Que contient la serre de Nacre ?", "conversation-simulee", db_path=path,
            responder=recall_responder, approved_memory_ids=[candidate_id],
        )
        [approved] = get_approved_memories(path, [candidate_id])

        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("UPDATE conversation_messages SET content = ? WHERE id = ?", (
                "Le récit de la serre a été réécrit.", candidate["source_message_id"],
            ))
        try:
            get_approved_memories(path, [candidate_id])
        except LookupError:
            revoked = True
        else:
            revoked = False

        return {
            **summary, "later_conversation_id": later,
            "source_quote": candidate["content"], "approved_memory": approved,
            "later_answer": answer, "revoked_after_source_edit": revoked,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interactive", action="store_true", help="Demande une décision pour chaque citation fictive.")
    args = parser.parse_args()
    print(json.dumps(run_demo(interactive=args.interactive), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
