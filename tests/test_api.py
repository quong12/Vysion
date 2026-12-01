
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.memory import database

client = TestClient(app)


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    """Base temporaire : aucun souvenir réel modifié."""
    monkeypatch.setattr(
        database,
        "DB_PATH",
        tmp_path / "test_api.db"
    )
    database.initialize_database()


def test_health():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_search_api(isolated_db):
    database.add_memory(
        content="Un souvenir fictif de mon enfance.",
        source="test_api"
    )

    response = client.get(
        "/memories/search",
        params={"q": "enfance"}
    )

    assert response.status_code == 200

    data = response.json()

    assert data["count"] == 1
    assert data["results"][0]["source"] == "test_api"
    assert "enfance" in data["results"][0]["content"]
