"""Démo autonome : conversation fictive, SQLite temporaire, réponse simulée."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from app.conversation.store import add_message, create_conversation
from app.memory.preview import preview_message_extraction


DEMO_TEXT = "Je crois me souvenir d'un voyage à Lille en 2012, sans certitude sur la date."


def main():
    with TemporaryDirectory(prefix="doublenumerique-demo-") as directory:
        demo_db = Path(directory) / "fiction.db"
        conversation_id = create_conversation(db_path=demo_db)
        message_id = add_message(conversation_id, "user", DEMO_TEXT, db_path=demo_db)
        add_message(conversation_id, "assistant", "Réponse fictive pour cette démonstration.", db_path=demo_db)

        report = preview_message_extraction(
            db_path=demo_db,
            conversation_id=conversation_id,
            source_message_id=message_id,
            model="modele-simule",
            responder=lambda messages, model: json.dumps({"quotes": [DEMO_TEXT]}),
        )
        with closing(sqlite3.connect(demo_db.as_uri() + "?mode=ro", uri=True)) as conn:
            report["stored_memories"] = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
