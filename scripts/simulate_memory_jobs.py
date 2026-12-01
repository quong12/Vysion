"""Démo de file persistante sur base temporaire et réponses simulées uniquement."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from app.conversation.store import add_message, create_conversation
from app.memory.candidates import get_candidates
from app.memory.jobs import get_jobs
from app.memory.worker import initialize_worker, process_pending_jobs


DEMO_TEXT = "Je crois me souvenir d'un voyage à Lille en 2012, sans certitude sur la date."


def main():
    with TemporaryDirectory(prefix="doublenumerique-jobs-") as directory:
        demo_db = Path(directory) / "fiction.db"
        conversation_id = create_conversation(db_path=demo_db)
        initialize_worker(demo_db)
        add_message(conversation_id, "user", DEMO_TEXT, db_path=demo_db)
        add_message(conversation_id, "assistant", "Réponse fictive.", db_path=demo_db)

        calls = 0

        def simulated_responder(messages, model):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TimeoutError("Panne simulée de la première tentative.")
            return json.dumps({"quotes": [DEMO_TEXT, DEMO_TEXT]})

        results = process_pending_jobs(
            db_path=demo_db, model="modele-simule", responder=simulated_responder,
        )
        with closing(sqlite3.connect(demo_db.as_uri() + "?mode=ro", uri=True)) as conn:
            memories = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        print(json.dumps({
            "mode": "simulation", "results": results, "jobs": get_jobs(demo_db),
            "candidates": get_candidates(demo_db), "stored_memories": memories,
        }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
