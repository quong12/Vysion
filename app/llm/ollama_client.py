from dataclasses import dataclass

import httpx

OLLAMA_URL = "http://127.0.0.1:11434/api/chat"


@dataclass(frozen=True)
class ChatReply:
    content: str
    done_reason: str | None = None
    eval_count: int | None = None
    prompt_eval_count: int | None = None


class IncompleteChatReply(ValueError):
    """Ollama a envoyé un résultat non final pour une requête sans streaming."""


def generate_response(messages: list[dict], model: str, **options) -> str:
    """Interface texte conservée pour l'extraction et les appels historiques."""
    return generate_chat_reply(messages, model, **options).content


def generate_chat_reply(
    messages: list[dict],
    model: str,
    *,
    response_format: str | dict | None = None,
    temperature: float | None = None,
    client: httpx.Client | None = None,
    think: bool | None = None,
    num_predict: int | None = None,
    num_ctx: int | None = None,
) -> ChatReply:
    """Interroge un modèle Ollama local."""

    if not messages:
        raise ValueError("La conversation est vide.")

    if not isinstance(model, str) or not model.strip():
        raise ValueError("Nom de modèle obligatoire.")

    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
    }

    if response_format is not None:
        payload["format"] = response_format

    if think is not None:
        payload["think"] = think
    options = {
        key: value for key, value in {"temperature": temperature, "num_predict": num_predict, "num_ctx": num_ctx}.items()
        if value is not None
    }
    if options:
        payload["options"] = options

    if client is None:
        response = httpx.post(OLLAMA_URL, json=payload, timeout=120.0)
    else:
        response = client.post("/api/chat", json=payload)

    response.raise_for_status()

    result = response.json()
    content = result["message"]["content"]

    done_reason = result.get("done_reason")
    eval_count = result.get("eval_count")
    prompt_eval_count = result.get("prompt_eval_count")
    if result.get("done") is False:
        raise IncompleteChatReply("Réponse Ollama incomplète.")
    if (
        not isinstance(content, str)
        or (done_reason is not None and not isinstance(done_reason, str))
        or any(count is not None and (type(count) is not int or not 0 <= count < 2**31)
               for count in (eval_count, prompt_eval_count))
    ):
        raise ValueError("Réponse Ollama invalide.")

    return ChatReply(content, done_reason, eval_count, prompt_eval_count)
