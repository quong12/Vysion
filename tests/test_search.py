
import pytest

from app.memory import database
from app.memory.search import search_memories


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    """Utilise une base temporaire."""
    monkeypatch.setattr(
        database,
        "DB_PATH",
        tmp_path / "test_search.db"
    )
    database.initialize_database()


def test_search_existing_memories(isolated_db):
    memory_id = database.add_memory(
        "Au collège, j'avais du mal à faire confiance.",
        "conversation",
        event_date="2020-01-01"
    )

    database.add_memory(
        "J'aimais beaucoup les mathématiques.",
        "conversation"
    )

    results = search_memories("confiance")

    assert len(results) == 1
    assert results[0]["id"] == memory_id
    assert results[0]["source"] == "conversation"


def test_new_memories_are_indexed(isolated_db):
    # Initialise l'index avant l'ajout du souvenir.
    assert search_memories("independance") == []

    database.add_memory(
        "L'indépendance est très importante pour moi.",
        "conversation"
    )

    results = search_memories("independance")

    assert len(results) == 1
    assert "indépendance" in results[0]["content"]


def test_empty_search(isolated_db):
    assert search_memories("") == []
    assert search_memories("!!!") == []
