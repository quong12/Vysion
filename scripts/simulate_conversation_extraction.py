"""Conversation V0.7 fictive, file persistante et traitement explicite hors ligne."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from app.conversation.service import send_message
from app.conversation.store import create_conversation, get_messages, initialize_conversations
from app.memory.candidates import get_candidates
from app.memory.jobs import get_jobs
from app.memory.worker import process_next_job


DEMO_TEXT = "Je crois me souvenir d'un voyage à Lille en 2012, sans certitude sur la date."
DEMO_ANSWER = "Réponse simulée : nous garderons cette incertitude sur la date."


def run_demo() -> dict:
    """Ne prend aucun chemin personnel ; détruit sa base avant de retourner."""
    with TemporaryDirectory(prefix="doublenumerique-conversation-") as directory:
        path = Path(directory) / "fiction.db"
        initialize_conversations(db_path=path, enable_extraction=True)
        conversation_id = create_conversation(db_path=path)
        steps = []

        def conversation_responder(messages, model):
            [job] = get_jobs(path)
            assert job["status"] == "pending" and job["attempts"] == 0
            assert messages[-1] == {"role": "user", "content": DEMO_TEXT}
            steps.extend(["message_and_job_committed", "conversation_response"])
            return DEMO_ANSWER

        answer = send_message(
            conversation_id, DEMO_TEXT, "conversation-simulee",
            db_path=path, responder=conversation_responder,
        )
        before_processing = get_jobs(path)

        def unavailable_extractor(messages, model):
            steps.append("explicit_extraction_failure")
            raise TimeoutError("Panne fictive, non journalisée.")

        def simulated_extractor(messages, model):
            steps.append("explicit_extraction_retry")
            assert messages[-1] == {"role": "user", "content": DEMO_TEXT}
            return json.dumps({"quotes": [DEMO_TEXT, DEMO_TEXT, "Citation inventée."]})

        failed = process_next_job(
            db_path=path, model="extraction-simulee", responder=unavailable_extractor,
        )
        jobs_after_failure = get_jobs(path)
        succeeded = process_next_job(
            db_path=path, model="extraction-simulee", responder=simulated_extractor,
        )
        idle = process_next_job(
            db_path=path, model="extraction-simulee", responder=simulated_extractor,
        )
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            memories = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        return {
            "mode": "simulation", "version": "0.7", "steps": steps,
            "answer": answer, "messages": get_messages(conversation_id, db_path=path),
            "jobs_before_processing": before_processing,
            "jobs_after_failure": jobs_after_failure,
            "results": [failed, succeeded], "idle_result": idle,
            "jobs": get_jobs(path), "candidates": get_candidates(path),
            "stored_memories": memories,
        }


def main():
    print(json.dumps(run_demo(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
