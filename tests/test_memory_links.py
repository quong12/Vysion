
import sqlite3

import pytest

from app.memory import database
from app.memory.links import add_link, get_links
from app.memory.models import RelationType


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    """Utilise une base temporaire pour les tests."""
    monkeypatch.setattr(
        database,
        "DB_PATH",
        tmp_path / "test_links.db"
    )
    database.initialize_database()


def test_create_memory_link(isolated_db):
    first = database.add_memory(
        "Je pensais différemment en 2020.",
        "conversation",
        event_date="2020-01-01"
    )

    second = database.add_memory(
        "Mon opinion a changé en 2026.",
        "conversation",
        event_date="2026-01-01"
    )

    link_id = add_link(
        first,
        second,
        RelationType.EVOLUTION,
        "Changement d'opinion possible."
    )

    links = get_links(first)

    assert link_id > 0
    assert len(links) == 1
    assert links[0]["target_memory_id"] == second
    assert links[0]["relation_type"] == "evolution"
    assert links[0]["status"] == "unverified"


def test_invalid_link_is_rejected(isolated_db):
    first = database.add_memory(
        "Souvenir de test",
        "test"
    )

    with pytest.raises(sqlite3.IntegrityError):
        add_link(
            first,
            999999,
            RelationType.RELATED,
            "Lien vers un souvenir inexistant"
        )
