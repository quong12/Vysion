"""Accès aux modèles de conversation installés dans Ollama."""

import logging

import httpx

from app.conversation.context import NUM_CTX, TEMPERATURE, TEMPLATE_RESERVE, message_cost
from app.llm.ollama_client import ChatReply, IncompleteChatReply, generate_chat_reply
from app.memory.assertion_proposals import ContextualExtraction, EXTRACTION_OUTPUT_TOKENS, ExtractionDiagnostic

DEFAULT_NUM_PREDICT = 1024
MIN_NUM_PREDICT = 128
MAX_NUM_PREDICT = 2048
LOGGER = logging.getLogger(__name__)


class OllamaUnavailable(Exception):
    pass


class LocalOllama:
    def __init__(self, client: httpx.Client, *, num_predict: int = DEFAULT_NUM_PREDICT):
        if type(num_predict) is not int or not MIN_NUM_PREDICT <= num_predict <= MAX_NUM_PREDICT:
            raise ValueError(f"num_predict doit être compris entre {MIN_NUM_PREDICT} et {MAX_NUM_PREDICT}.")
        self.client = client
        self.num_predict = num_predict

    def _get(self, path: str) -> dict:
        try:
            response = self.client.get(path, timeout=3.0)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise OllamaUnavailable("Ollama local est indisponible. Vérifiez le terminal.") from error
        if not isinstance(data, dict):
            raise OllamaUnavailable("Ollama a retourné des métadonnées invalides.")
        return data

    def list_models(self) -> list[str]:
        cloud = self._get("/api/status").get("cloud")
        if not isinstance(cloud, dict) or cloud.get("disabled") is not True:
            raise OllamaUnavailable("Impossible de confirmer que le cloud d’Ollama est désactivé.")
        models = self._get("/api/tags").get("models")
        if not isinstance(models, list):
            raise OllamaUnavailable("Ollama a retourné une liste de modèles invalide.")
        return [
            model["name"]
            for model in models
            if isinstance(model, dict)
            and isinstance(model.get("name"), str)
            and model["name"].strip()
            and not model["name"].lower().removesuffix(":latest").endswith("cloud")
            and not model.get("remote_model")
            and not model.get("remote_host")
            and isinstance(model.get("capabilities"), list)
            and "completion" in model["capabilities"]
        ]

    def respond(self, messages: list[dict], model: str) -> str:
        return self.respond_with_metadata(messages, model).content

    def respond_with_metadata(self, messages: list[dict], model: str) -> ChatReply:
        try:
            reply = generate_chat_reply(
                messages, model, client=self.client, think=False, num_predict=self.num_predict,
                num_ctx=NUM_CTX, temperature=TEMPERATURE,
            )
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as error:
            raise OllamaUnavailable("Ollama n’a pas pu produire de réponse.") from error
        if reply.prompt_eval_count is not None:
            estimated = sum(map(message_cost, messages))
            level = logging.DEBUG
            if (reply.prompt_eval_count > estimated + TEMPLATE_RESERVE
                    or reply.prompt_eval_count + self.num_predict > NUM_CTX):
                level = logging.WARNING
            LOGGER.log(level, "Contexte Ollama (%s) : %d jetons mesurés, %d estimés, fenêtre %d, sortie réservée %d.",
                       model, reply.prompt_eval_count, estimated, NUM_CTX, self.num_predict)
        return reply


    def respond_for_extraction(self, messages: list[dict], model: str) -> str:
        try:
            reply = generate_chat_reply(
                messages, model, client=self.client, think=False, num_predict=EXTRACTION_OUTPUT_TOKENS,
                num_ctx=NUM_CTX, temperature=0, response_format=ContextualExtraction.model_json_schema(),
            )
        except httpx.TimeoutException:
            raise ExtractionDiagnostic("ollama_timeout") from None
        except httpx.HTTPStatusError as error:
            if error.response.status_code in (400, 422) and any(
                term in error.response.text.lower() for term in ("schema", "grammar", "format")
            ):
                raise ExtractionDiagnostic("ollama_format_unsupported") from None
            raise ExtractionDiagnostic("ollama_unavailable") from None
        except httpx.HTTPError:
            raise ExtractionDiagnostic("ollama_unavailable") from None
        except IncompleteChatReply:
            raise ExtractionDiagnostic("output_incomplete") from None
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ExtractionDiagnostic("ollama_response_invalid") from None
        if reply.done_reason == "length" or (reply.done_reason is None and reply.eval_count == EXTRACTION_OUTPUT_TOKENS):
            raise ExtractionDiagnostic("output_truncated")
        if reply.done_reason not in (None, "stop") or not reply.content.strip():
            raise ExtractionDiagnostic("output_incomplete")
        if reply.prompt_eval_count is not None and reply.prompt_eval_count + EXTRACTION_OUTPUT_TOKENS > NUM_CTX:
            raise ExtractionDiagnostic("input_too_long")
        return reply.content
