"""Sondes de l'audit et variantes sur FastAPI, SQLite jetable et Ollama simulé."""

import json
import sqlite3
from contextlib import closing

import httpx
import pytest

from app.conversation.context import NUM_CTX, TEMPLATE_RESERVE, message_cost
from app.memory import preference_language, preferences
from app.memory.assertion_proposals import ExtractionResult, extraction_input, validate_proposals
from app.memory.chat_migration import migrate_chat_copy, validate_chat_version
from app.memory.jobs import connect_existing
from test_local_mvp import MODEL, client_for, inventory, new_conversation, send


def fake_ollama(received, replies=()):
    responses = iter(replies)

    def fake(request):
        if request.url.path != "/api/chat":
            return inventory(request)
        received.append(json.loads(request.content))
        reply = next(responses, "Réponse libre de test.")
        if isinstance(reply, tuple):
            content, reason = reply
        else:
            content, reason = reply, "stop"
        return httpx.Response(200, json={"message": {"content": content}, "done_reason": reason})

    return fake


@pytest.mark.parametrize("reply", [
    "C'est noté.",
    "Je retiens trois arguments pour structurer la réponse.",
    "J'ai oublié de préciser le temps de cuisson.",
    "La commande DELETE retire les lignes. Le bouton confirme la suppression du souvenir.",
    "J'ai enregistré la chaîne hexadécimale dans l'exemple.",
    "Écrivez « C'est enregistré » dans le script de dialogue.",
    "Promis, je n'oublierai pas cette information.",
    "C'est retenu !",
    "Je l'ai ajouté à tes souvenirs.",
    "I'll remember that for future chats.",
    "Ta fiche personnelle vient d'être actualisée.",
    "Je garderai ça pour la suite, promis.",
    "Tu retrouveras cette info dans ta mémoire personnelle.",
    "Saved to your preferences.",
])
def test_original_prose_and_authoritative_empty_manifest(tmp_path, reply):
    captured = []
    path = tmp_path / "audit.sqlite"
    with client_for(path, fake_ollama(captured, [reply])) as client:
        user, answer = send(client, new_conversation(client), "Traduis cette phrase.").raise_for_status().json()["messages"]
        assert user["memory_events"] == []
        assert answer["reply_kind"] == "model" and answer["content"] == reply
        assert client.get("/api/memories").json()["memories"] == []
    assert json.loads(captured[0]["messages"][-1]["content"])["operations_memoire"] == []


@pytest.mark.parametrize(("question", "route"), [
    ("C’est quoi déjà mon animal préféré ?", "model"),
    ("Entre tous les animaux, lequel me plaît davantage selon toi ?", "model"),
    ("Que sais-tu de moi ?", "model"),
    ("Un poème inspiré de mes goûts en matière d’animaux ?", "model"),
    ("Quel est mon animal préféré ?", "application"),
    ("Quel animal je préfère ?", "application"),
    ("Recommande-moi un film.", "abstention"),
])
def test_recall_routes_with_verified_evidence_or_abstention(tmp_path, question, route):
    calls = []
    quote = "Mon animal préféré est le chat."
    path = tmp_path / "recall.sqlite"
    with client_for(path, inventory) as client:
        source = send(client, new_conversation(client), quote).raise_for_status().json()["messages"][0]
    with client_for(path, fake_ollama(calls)) as client:
        _, answer = send(client, new_conversation(client), question).raise_for_status().json()["messages"]
    if route == "application":
        assert not calls and answer["reply_kind"] == "application" and answer["source_message_id"] == source["id"]
        assert "chat" in answer["content"]
    else:
        turn = json.loads(calls[0]["messages"][-1]["content"])
        if route == "abstention":
            assert turn["rappel_memoire"] == "aucune_source_fournie" and turn["souvenirs_approuves"] == []
            assert turn["motif_rappel"] == "aucune_assertion_active_pertinente"
        else:
            [hit] = turn["souvenirs_approuves"]
            assert hit["source_message_id"] == source["id"] and hit["content"] == quote
            assert hit["modality"] == "declared" and hit["declared_at"] == source["created_at"]
            assert answer["reply_context"]["injected_candidate_ids"] == [source["memory_events"][0]["candidate_id"]]


@pytest.mark.parametrize(("proposal", "recorded"), [
    ("Mon animal préféré est le chat.", True),
    ("Mon animal préféré, c'est le chat.", True),
    ("Mon animal prefere est le chat.", True),
    ("Le chat, c'est mon animal préféré.", True),
    ("Je préfère les chats.", True),
    ("Je préfère les renars.", True),
    ("Mon animal préféré est le koala.", False),
    ("Ma couleur préférée est le bleu marine.", False),
    ("J’adore les chats.", False),
    ("S’il fallait que je choisisse, ce serait peut-être le chat.", False),
    ("Mon animal préféré est le chat et ma couleur préférée est le bleu.", False),
    ("Mon animal favori est le chien.", True),
    ("Ma sœur dit que son animal préféré est le chat.", False),
    ("Mon animal préféré serait le chat.", False),
    ("Mon animal préféré est le chat ?", False),
])
def test_preference_language_coverage_is_explicit(tmp_path, proposal, recorded):
    path = tmp_path / "paraphrase.sqlite"
    with client_for(path, fake_ollama([])) as client:
        user, _ = send(client, new_conversation(client), proposal).raise_for_status().json()["messages"]
        assert bool(user["memory_events"]) == recorded
        assert bool(client.get("/api/memories").json()["memories"]) == recorded


def test_scope_survives_turns_and_restart_then_allows_own_declaration(tmp_path):
    path = tmp_path / "scope.sqlite"
    with client_for(path, fake_ollama([])) as client:
        conversation = new_conversation(client)
        send(client, conversation, "On fait un jeu de rôle. J'incarne quelqu’un d’autre.").raise_for_status()
        send(client, conversation, "Continue la scène.").raise_for_status()
    with client_for(path, fake_ollama([])) as client:
        for sentence in [
            "Mon animal préféré est le loup.",
            "Fin du jeu de rôle.",
            "Je vais te recopier ce que ma sœur m’a écrit :",
            "Ma couleur préférée est le jaune.",
        ]:
            log = send(client, conversation, sentence).raise_for_status().json()["messages"]
            assert log[-2]["memory_events"] == []
        assert client.get("/api/memories").json()["memories"] == []
        log = send(client, conversation, "Ma couleur préférée est le vert.").raise_for_status().json()["messages"]
        assert log[-2]["memory_events"][0]["status"] == "current"


def test_transitive_reply_context_excludes_paraphrases_and_continuation_after_retraction(tmp_path):
    calls = []
    path = tmp_path / "lineage.sqlite"
    handler = fake_ollama(calls, ["Le canidé fidèle traverse la forêt.", ("La laisse de cuir", "length")])
    with client_for(path, handler) as client:
        origin, dialogue = new_conversation(client), new_conversation(client)
        send(client, origin, "Mon animal préféré est le chien.").raise_for_status()
        send(client, dialogue, "Écris un poème sur mon animal préféré.").raise_for_status()
        partial = send(client, dialogue, "Repars de ce poème.").raise_for_status().json()["messages"][-1]
        assert "canidé fidèle" in json.dumps(calls[1]["messages"], ensure_ascii=False)
        assert partial["reply_context"]["candidate_ids"] and partial["reply_context"]["injected_candidate_ids"] == []
        log = send(client, origin, "Oublie mon animal préféré.").raise_for_status().json()["messages"]
        assert log[-2]["memory_events"][0]["status"] == "retracted"
    with client_for(path, fake_ollama(calls)) as client:
        resume = f"/api/conversations/{dialogue}/messages/{partial['id']}/continue"
        assert client.post(resume, json={"offset": len(partial["content"]), "model": MODEL}).status_code == 409
        send(client, dialogue, "Propose une autre idée.").raise_for_status()
        send(client, new_conversation(client), "Un poème sur mon animal préféré.").raise_for_status()
    for call in calls[-2:]:
        actual = json.dumps(call["messages"], ensure_ascii=False)
        assert all(s not in actual for s in ("canidé fidèle", "laisse de cuir", "chien"))
        assert json.loads(call["messages"][-1]["content"])["souvenirs_approuves"] == []


def test_context_budget_and_long_current_message(tmp_path):
    calls = []
    older_answers = ["Une explication détaillée pour la vérification. " * 75] * 6
    with client_for(tmp_path / "budget.sqlite", fake_ollama(calls, older_answers), num_predict=1024) as client:
        conversation = new_conversation(client)
        send(client, conversation, "Trace à écarter.").raise_for_status()
        for index in range(5):
            send(client, conversation, f"Ancienne question {index}.").raise_for_status()
        send(client, conversation, "Question récente.").raise_for_status()
        send(client, conversation, "é" * 3000).raise_for_status()
    assert len(calls) == 8
    recent = calls[-1]["messages"]
    assert [message["content"] for message in recent[-3:-1]] == [
        "Question récente.", "Réponse libre de test.",
    ]
    assert json.loads(recent[-1]["content"])["demande_actuelle"] == "é" * 3000
    assert all(message["content"] != "Trace à écarter." for message in recent)
    for payload in calls:
        options = payload["options"]
        assert (options["num_ctx"], options["temperature"]) == (NUM_CTX, 0.2)
        assert sum(map(message_cost, payload["messages"])) + options["num_predict"] + TEMPLATE_RESERVE <= NUM_CTX


def test_prompt_eval_count_diagnoses_over_budget_without_logging_the_prompt(tmp_path, caplog):
    marker = "Texte confidentiel dans le prompt."

    def ollama(request):
        if request.url.path != "/api/chat":
            return inventory(request)
        return httpx.Response(200, json={
            "message": {"content": "Réponse valide."},
            "prompt_eval_count": NUM_CTX - 512,
            "eval_count": 4,
        })

    with client_for(tmp_path / "diagnostic.sqlite", ollama) as client:
        send(client, new_conversation(client), marker).raise_for_status()
    records = [record for record in caplog.records if record.name == "app.local_ollama"]
    assert len(records) == 1 and str(NUM_CTX - 512) in records[0].getMessage()
    assert marker not in caplog.text


def test_deletion_zeroes_fixture_marker_and_vacuum_is_fixture_only(tmp_path):
    path = tmp_path / "deleted.sqlite"
    marker = b"SecretSynthetiqueF423292ad1"
    with client_for(path, fake_ollama([])) as client:
        conversation = new_conversation(client)
        send(client, conversation, marker.decode()).raise_for_status()
        assert marker in path.read_bytes()
        assert client.delete(f"/api/conversations/{conversation}").is_success
        assert client.get(f"/api/conversations/{conversation}").status_code == 404
    assert marker not in path.read_bytes()
    with closing(connect_existing(path)) as conn:
        assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
        conn.execute("VACUUM")
    assert marker not in path.read_bytes()


def test_deletion_removes_indexed_assertion_and_its_proof(tmp_path):
    path = tmp_path / "deleted-assertion.sqlite"
    with client_for(path, fake_ollama([])) as client:
        conversation = new_conversation(client)
        send(client, conversation, "Mon plat préféré est la tartiflette.").raise_for_status()
        assert b"tartiflette" in path.read_bytes()
        assert client.delete(f"/api/conversations/{conversation}").is_success
        assert client.get("/api/memories").json()["memories"] == []
    assert b"tartiflette" not in path.read_bytes()
    with closing(connect_existing(path, read_only=True)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM memory_assertions_fts").fetchone()[0] == 0


def test_structured_value_and_evidence_survive_parser_change_and_migration(tmp_path, monkeypatch):
    source = tmp_path / "origin.sqlite"
    backup = tmp_path / "backup.sqlite"
    destination = tmp_path / "migrated.sqlite"
    quote = "Je préfère les renars."
    with client_for(source, inventory) as client:
        conversation = new_conversation(client)
        utterance, confirmation = send(client, conversation, quote).raise_for_status().json()["messages"]
        assert confirmation["reply_kind"] == "application"
    with closing(connect_existing(source)) as conn, conn:
        conn.execute("DELETE FROM memory_assertions")
    snapshot = source.read_bytes()
    assert migrate_chat_copy(source, backup, destination) == (1, [])
    assert source.read_bytes() == snapshot and not validate_chat_version(backup)
    assert validate_chat_version(destination)
    with pytest.raises(FileExistsError):
        migrate_chat_copy(source, backup, destination)

    monkeypatch.setattr(preference_language, "VALUE_ALIASES", {})
    def disabled_parser(*args, **kwargs):
        pytest.fail("Une assertion matérialisée ne peut pas relire la grammaire.")

    monkeypatch.setattr(preferences, "_claim_for_review", disabled_parser)
    with client_for(destination, fake_ollama([])) as client:
        [stored] = client.get("/api/memories").json()["memories"]
        assert (stored["value"], stored["content"], stored["source_message_id"]) == ("renard", quote, utterance["id"])
        assert not stored["favorite_attested"]


def test_explicit_retry_has_no_second_mutation(tmp_path):
    with client_for(tmp_path / "retry.sqlite", inventory) as client:
        conversation = new_conversation(client)
        text = "Retiens que mon animal préféré est le renard."
        first = send(client, conversation, text).raise_for_status().json()["messages"]
        second = send(client, conversation, text).raise_for_status().json()["messages"]
        assert len(first[-2]["memory_events"]) == 1
        assert second[-2]["memory_events"] == []
        assert len(client.get("/api/memories").json()["memories"]) == 1


def test_backfill_keeps_conflict_history_and_retraction(tmp_path):
    source = tmp_path / "origin.sqlite"
    destination = tmp_path / "migrated.sqlite"
    with client_for(source, inventory) as client:
        conversation = new_conversation(client)
        for text in [
            "En 2020, mon animal préféré était le renard.",
            "Mon animal préféré est le chat.",
            "Mon animal préféré est le chien.",
            "Ma couleur préférée est le bleu.",
            "Oublie ma couleur préférée.",
            "Je préfère les pizzas.",
        ]:
            send(client, conversation, text).raise_for_status()
        before = {retired: client.get("/api/memories", params={"retracted": retired}).json()
                  for retired in (True, False)}
    with closing(connect_existing(source)) as conn, conn:
        conn.execute("DELETE FROM memory_assertions")
    assert migrate_chat_copy(source, tmp_path / "backup.sqlite", destination) == (5, [])
    captured = []
    with client_for(destination, fake_ollama(captured)) as client:
        for retired, expected in before.items():
            assert client.get("/api/memories", params={"retracted": retired}).json() == expected
        send(client, new_conversation(client), "Écris un conte sur mes animaux ou mes couleurs.").raise_for_status()
        assert json.loads(captured[-1]["messages"][-1]["content"])["souvenirs_approuves"] == []


def test_v014_contract_keeps_even_validated_declaration_proposed():
    quote = "J’ai déménagé à Lyon en 2022."
    message = {"role": "user", "id": 7, "content": quote, "memory_scope": "personal",
               "created_at": "2026-11-29T12:34:56+00:00"}
    assert "$defs" in ExtractionResult.model_json_schema()
    assert extraction_input(message, [message] * 8)["previous"] == [{"role": "user", "content": quote}] * 4
    raw = {"subject": "self", "predicate": "residence.move", "object": "Lyon", "polarity": 1,
           "modality": "declared", "quote": quote, "start": 0, "end": len(quote), "valid_on": "2022"}
    def validate(proposal, source=message):
        return validate_proposals(json.dumps({"proposals": [proposal]}), source, {"residence.move"})

    [result] = validate(raw)
    assert result["status"] == "proposed" and result["valid_precision"] == "year"
    assert result["evidence"]["quote"] == quote and result["evidence"]["source_message_id"] == 7
    for change in [{"subject": "sister"}, {"end": len(quote) - 1}, {"valid_on": "2023"}]:
        with pytest.raises(ValueError):
            validate({**raw, **change})
    with pytest.raises(ValueError):
        validate(raw, {**message, "memory_scope": "fiction"})
