import httpx
import pytest

from app.memory import database


@pytest.fixture(autouse=True)
def isolate_storage_and_network(tmp_path, monkeypatch):
    """Chaque test utilise du stockage jetable et aucun vrai appel HTTP."""
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "isolated_memory.db")

    def reject_network(*args, **kwargs):
        raise AssertionError("Les tests doivent simuler les appels HTTP/Ollama.")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reject_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", reject_network)
