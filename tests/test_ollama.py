
from app.llm import ollama_client


def test_ollama_response(monkeypatch):

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "message": {
                    "role": "assistant",
                    "content": "Bonjour, je suis ton double numérique."
                }
            }

    def fake_post(url, json, timeout):
        assert url == ollama_client.OLLAMA_URL
        assert json["model"] == "modele-test"
        assert json["messages"][0]["content"] == "Salut"
        return FakeResponse()

    monkeypatch.setattr(
        ollama_client.httpx,
        "post",
        fake_post
    )

    result = ollama_client.generate_response(
        messages=[
            {"role": "user", "content": "Salut"}
        ],
        model="modele-test"
    )

    assert result == "Bonjour, je suis ton double numérique."
