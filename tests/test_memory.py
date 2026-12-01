import pytest
import sqlite3
from app.memory.models import MemoryType
from app.memory import database


def test_memory_persistence(tmp_path, monkeypatch):
    # Utilise une base temporaire, sans toucher
    # à tes véritables souvenirs.
    test_db = tmp_path / "test_memory.db"
    monkeypatch.setattr(database, "DB_PATH", test_db)

    database.initialize_database()

    memory_id = database.add_memory(
        content="Un souvenir de test",
        source="test",
        event_date="2020-01-01"
    )

    assert memory_id == 1

    # Simule un nouvel accès à la base
    database.initialize_database()
    memories = database.get_memories()

    assert len(memories) == 1
    assert memories[0]["content"] == "Un souvenir de test"
    assert memories[0]["source"] == "test"
    assert memories[0]["privacy"] == "private"


def test_empty_memory_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(
        database, "DB_PATH", tmp_path / "test_memory.db"
    )

    with pytest.raises(ValueError):
        database.add_memory("", "test")


def test_legacy_migration(tmp_path, monkeypatch):
    test_db = tmp_path / "legacy_memory.db"
    monkeypatch.setattr(database, "DB_PATH", test_db)

    # Simule une ancienne base V0.1
    with sqlite3.connect(test_db) as conn:
        conn.execute("""
            CREATE TABLE memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                source TEXT NOT NULL,
                event_date TEXT,
                privacy TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        conn.execute("""
            INSERT INTO memories
            (content, source, privacy, created_at)
            VALUES (?, ?, ?, ?)
        """, (
            "Ancien souvenir",
            "ancienne_source",
            "private",
            "2026-01-01T12:00:00+00:00"
        ))

    database.initialize_database()

    memories = database.get_memories()

    assert len(memories) == 1
    assert memories[0]["content"] == "Ancien souvenir"
    assert memories[0]["memory_type"] == "legacy"
    assert memories[0]["status"] == "unverified"

    # Vérifie que les nouveaux souvenirs sont typés
    database.add_memory(
        "Nouvelle hypothèse",
        "analyse_ia",
        memory_type=MemoryType.HYPOTHESIS
    )

    memories = database.get_memories()

    assert len(memories) == 2
    assert memories[1]["memory_type"] == "hypothesis"
