from contextlib import closing

import httpx
import pytest

from app.conversation import store
from app.memory import preferences
from app.memory.jobs import connect_existing, get_jobs
from app.memory.preference_language import parse_claims
from app.memory.review import get_candidate_review, list_candidate_reviews
from app.memory.sources import content_digest, read_source_message
from test_local_mvp import client_for, inventory, new_conversation, send
from test_memory_retractions import messages, say
from test_preference_timeline import memories, value_source


FIRST = "je préfère maintenant les chat retiens le"
SECOND = "avant je préférais les renard maintenant les chats, change cette information"
NOW = "Quels animaux est-ce que je préfère maintenant ?"
BEFORE = "Quels animaux est-ce que je préférais avant ?"
FAVORITE = "Quel est mon animal préféré ?"
OBSERVED = "2026-11-29T10:00:00+00:00"
FOX = "mon animal préféré est le renard retiens le"
DENIAL = "c'était un test, je n'ai jamais aimé les renards"
NO_LONGER = "je ne préfère plus les renard mais les chats"
UPDATE_MEMORY = "modifie la mémoire pour noter que je préfère les chat et non les renard"
DENIAL_WITHOUT_COMMA = "c'était un test je n'ai jamais aimé les renard"
FAKE_CONFIRMATIONS = [
    "Je note avec plaisir cette préférence ! 😊",
    "Je vais corriger ma mémoire et effacer cette information.",
]


def screenshot_reply(request):
    if request.url.path != "/api/chat":
        return inventory(request)
    return httpx.Response(200, json={"message": {"content": FAKE_CONFIRMATIONS[0]}})


@pytest.mark.parametrize(("content", "old_status"), [
    (NO_LONGER, "historical"),
    (UPDATE_MEMORY, "uncertain"),
])
def test_screenshot_replacements_apply_to_general_tastes(tmp_path, content, old_status):
    path = tmp_path / "replacement.sqlite3"
    with client_for(path, screenshot_reply) as client:
        conversation = new_conversation(client)
        fox, _ = say(client, conversation, "Je préfère les renards.")
        source, reply = say(client, conversation, content)[-2:]
        assert "J’ai enregistré localement" in reply["content"]
        assert reply["source_message_id"] == source["id"]
        old, current = memories(client)
        assert (old["value"], old["status"], old["source_message_id"]) == ("renard", old_status, fox["id"])
        assert (current["value"], current["status"], current["general"]) == ("chat", "current", True)
        assert get_candidate_review(path, current["id"])["source_content"] == content
        assert "déjà enregistrée" in say(client, conversation, content)[-1]["content"]
        assert memories(client) == [old, current]

    with client_for(path, inventory) as client:
        other = new_conversation(client)
        value_source(say(client, other, NOW)[-1], "chat", conversation, source)
        assert "pas de préférence actuelle" in say(client, other, FAVORITE)[-1]["content"]
        if old_status == "historical":
            value_source(say(client, other, BEFORE)[-1], "renard", conversation, fox)
        else:
            assert "pas d’ancienne préférence" in say(client, other, BEFORE)[-1]["content"]


@pytest.mark.parametrize("initial", ["mon animal préféré est le renard", "Je préfère les renards."])
def test_screenshot_retraction_without_comma_and_no_resurrection(tmp_path, initial):
    path = tmp_path / "retraction.sqlite3"
    with client_for(path, screenshot_reply) as client:
        conversation = new_conversation(client)
        source, _ = say(client, conversation, initial)
        correction, reply = say(client, conversation, DENIAL_WITHOUT_COMMA)[-2:]
        assert "J’ai supprimé cette préférence de ma mémoire active" in reply["content"]
        assert memories(client) == []
        [withdrawn] = list_candidate_reviews(path, source_conversation_id=conversation)
        assert withdrawn["correction_message_id"] == correction["id"]
        assert withdrawn["source_message_id"] == source["id"] and withdrawn["temporal_status"] == "retracted"
        assert messages(client, conversation)[0]["memory_retracted"]

        current, _ = say(client, conversation, NO_LONGER)[-2:]
        assert "déjà enregistrée" in say(client, conversation, UPDATE_MEMORY)[-1]["content"]
        assert [(item["value"], item["status"]) for item in memories(client)] == [("chat", "current")]
    with client_for(path, inventory) as client:
        other = new_conversation(client)
        value_source(say(client, other, NOW)[-1], "chat", conversation, current)
        assert "pas d’ancienne préférence" in say(client, other, BEFORE)[-1]["content"]
        assert "pas de préférence actuelle" in say(client, other, FAVORITE)[-1]["content"]


@pytest.mark.parametrize("answer", FAKE_CONFIRMATIONS)
def test_screenshot_style_promises_remain_model_prose_without_a_write(tmp_path, answer):
    def fake(request):
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": answer}})
        return inventory(request)

    with client_for(tmp_path / "guard.sqlite3", fake) as client:
        request, reply = say(client, new_conversation(client), "On peut discuter des chats ?")
        assert request["memory_events"] == []
        assert reply["content"] == answer and reply["reply_kind"] == "model"
        assert "source_message_id" not in reply
        assert memories(client) == []


def test_unknown_memory_update_gets_a_deterministic_reply(tmp_path):
    with client_for(tmp_path / "missing.sqlite3", inventory) as client:
        _, reply = say(client, new_conversation(client), "Modifie la mémoire pour noter que je préfère les animaux imaginaires.")
        assert "quelle préférence modifier" in reply["content"]
        assert memories(client) == []


@pytest.mark.parametrize("content", [NO_LONGER, UPDATE_MEMORY])
def test_screenshot_replacement_preserves_unrelated_active_preference(tmp_path, content):
    path = tmp_path / "other-active.sqlite3"
    with client_for(path, inventory) as client:
        conversation = new_conversation(client)
        say(client, conversation, "Je préfère les chevaux.")
        assert "Le souvenir actif ne correspond pas" in say(client, conversation, content)[-1]["content"]
        assert {(item["value"], item["status"]) for item in memories(client)} == {
            ("cheval", "conflicted"), ("chat", "conflicted"),
        }
        assert "pas d’ancienne préférence" in say(client, conversation, BEFORE)[-1]["content"]


@pytest.mark.parametrize("content", [
    f"Si {NO_LONGER}, que ferais-tu ?",
    f"Dans mon roman, {NO_LONGER}.",
    f"« {UPDATE_MEMORY} »",
    "Je ne préfère plus les renards mais les chats ou les chiens.",
    "Modifie la mémoire pour noter que je préfère les chats et non le bleu.",
])
def test_screenshot_forms_require_an_unambiguous_personal_declaration(content):
    assert parse_claims(content, OBSERVED) == ()


@pytest.mark.parametrize(("content", "past_attested"), [
    ("Je ne préfère plus le cheval, mais maintenant je préfère les chats, retiens-le.", True),
    ("Mets à jour ta mémoire pour noter que je prefère les chats et pas les chevaux.", False),
])
def test_contrasted_preference_supports_plural_and_accent_variants(content, past_attested):
    [claim] = parse_claims(content, OBSERVED)
    assert (claim.value, claim.contrasted_value) == ("chat", "cheval")
    assert claim.topic.general and claim.transition and (claim.previous_was_preferred is past_attested)


@pytest.mark.parametrize(("content", "expected"), [
    (FIRST, [("chat", "present")]),
    (SECOND, [("renard", "past"), ("chat", "present")]),
    ("je préfère maintenant les chats, retiens-le", [("chat", "present")]),
    ("avant je préférais les renards mais maintenant je préfère les chats", [("renard", "past"), ("chat", "present")]),
    ("désormais je préfère les chats", [("chat", "present")]),
    ("Desormais je prefere les ecureuils memorise-le", [("écureuil", "present")]),
    ("Je préfère les chevaux désormais, retiens‑le !", [("cheval", "present")]),
])
def test_temporal_comparisons_are_grounded_general_tastes(content, expected):
    claims = parse_claims(content, OBSERVED)
    assert [(claim.value, claim.tense) for claim in claims] == expected
    assert all(claim.topic.general and not claim.favorite_attested for claim in claims)
    assert all(claim.quote in content and claim.period_start is None for claim in claims)
    assert claims[-1].transition


def test_both_reported_messages_persist_with_distinct_fox_sources(tmp_path):
    path = tmp_path / "capture.sqlite3"
    with client_for(path, inventory) as client:
        a = new_conversation(client)
        fake_fox, confirmation = say(client, a, FOX)
        assert confirmation["source_message_id"] == fake_fox["id"]
        assert "supprimé cette préférence" in say(client, a, DENIAL)[-1]["content"]
        assert memories(client) == []

        cat, confirmation = say(client, a, FIRST)[-2:]
        assert "J’ai enregistré" in confirmation["content"]
        assert confirmation["source_message_id"] == cat["id"]
        transition, confirmation = say(client, a, SECOND)[-2:]
        assert "J’ai enregistré « renard »" in confirmation["content"]
        assert {item["source_message_id"] for item in confirmation["memory_sources"]} == {cat["id"], transition["id"]}
        current, previous = memories(client)
        assert (current["value"], current["status"], current["source_message_id"]) == ("chat", "current", cat["id"])
        assert (previous["value"], previous["status"], previous["source_message_id"]) == ("renard", "historical", transition["id"])
        assert previous["superseded_by"] == current["id"] and previous["period_text"] == "avant"
        assert not previous["period_start"] and not current["period_start"]
        assert previous["observed_at"] == transition["created_at"]
        review = get_candidate_review(path, previous["id"])
        assert review["source_content_sha256"] == content_digest(SECOND)
        [span] = review["source_spans"]
        assert SECOND[span["start"]:span["end"]] == "avant je préférais les renard"

        b = new_conversation(client)
        value_source(say(client, b, NOW)[-1], "chat", a, cat)
        value_source(say(client, b, BEFORE)[-1], "renard", a, transition)
        assert "pas de préférence actuelle" in say(client, b, FAVORITE)[-1]["content"]
        assert "déjà enregistrée" in say(client, b, FIRST)[-1]["content"]
        assert "déjà enregistrée" in say(client, b, SECOND)[-1]["content"]
        assert memories(client) == [current, previous]
        assert len(get_jobs(path)) == 3

    with client_for(path, inventory) as restarted:
        c = new_conversation(restarted)
        value_source(say(restarted, c, NOW)[-1], "chat", a, cat)
        value_source(say(restarted, c, "Et avant ?")[-1], "renard", a, transition)
        assert "pas de préférence actuelle" in say(restarted, c, FAVORITE)[-1]["content"]
        assert messages(restarted, a)[0]["memory_retracted"]
        assert list_candidate_reviews(path, source_conversation_id=a)[0]["temporal_status"] == "retracted"


def test_general_and_favorite_transitions_are_independent(tmp_path):
    with client_for(tmp_path / "scope.sqlite3", inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        dog, _ = say(client, a, "Mon animal préféré est le chien.")
        say(client, a, "Je préfère les loups.")
        say(client, a, "Désormais je préfère les chats.")
        value_source(say(client, b, FAVORITE)[-1], "chien", a, dog)
        cat, _ = say(client, b, "finalement, mon animal préféré est le chat")[-2:]
        value_source(say(client, b, FAVORITE)[-1], "chat", b, cat)
        value_source(say(client, b, "Quel était mon animal préféré avant ?")[-1], "chien", a, dog)
        assert {(item["value"], item["status"], item["general"]) for item in memories(client)} == {
            ("chien", "historical", False), ("loup", "historical", True),
            ("chat", "current", False), ("chat", "current", True),
        }


def test_reported_pair_establishes_both_periods_without_an_active_memory(tmp_path):
    with client_for(tmp_path / "new.sqlite3", inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        source, reply = say(client, a, SECOND)
        assert "J’ai enregistré" in reply["content"]
        assert [(item["value"], item["status"]) for item in memories(client)] == [
            ("renard", "historical"), ("chat", "current"),
        ]
        value_source(say(client, b, NOW)[-1], "chat", a, source)
        value_source(say(client, b, BEFORE)[-1], "renard", a, source)


def test_replacement_command_offers_a_choice_if_both_scopes_match(tmp_path):
    with client_for(tmp_path / "command.sqlite3", inventory) as client:
        a = new_conversation(client)
        say(client, a, "Mon animal préféré est le chien.")
        say(client, a, "Je préfère les chiens.")
        proposal, reply = say(client, a, "Change le souvenir du chien en chat.")[-2:]
        assert "Plusieurs préférences correspondent" in reply["content"]
        assert len(proposal["preference_options"]) == 2
        assert all(item["value"] == "chien" for item in memories(client))
        say(client, a, proposal["preference_options"][1]["message"])
        active = [item for item in memories(client) if item["status"] == "current"]
        assert {(item["value"], item["general"]) for item in active} == {("chien", False), ("chat", True)}


def test_ambiguous_proposals_survive_restart_and_require_explicit_sending(tmp_path):
    path = tmp_path / "proposals.sqlite3"
    with client_for(path, inventory) as client:
        a = new_conversation(client)
        ambiguous, answer = say(client, a, "Maintenant c’est le chat, change cette information.")
        assert "Je n’ai pas pu déterminer" in answer["content"]
        assert "source_message_id" not in answer
        assert {option["label"] for option in ambiguous["preference_options"]} == {
            "animal préféré · chat", "goûts en matière d'animaux · chat",
        }
        assert memories(client) == [] and get_jobs(path) == []

    with client_for(path, inventory) as client:
        assert messages(client, a)[0] == ambiguous
        option = next(option for option in ambiguous["preference_options"] if option["label"].startswith("animal préféré"))
        source, confirmed = say(client, a, option["message"])[-2:]
        value_source(confirmed, "chat", a, source)
        assert source["id"] != ambiguous["id"]
        b = new_conversation(client)
        options, response = say(client, b, "Je préfère maintenant les chiens ou les chats ou les loups, retiens-le.")
        assert len(options["preference_options"]) == 3 and "source_message_id" not in response
        assert len(memories(client)) == 1
        value_source(say(client, b, FAVORITE)[-1], "chat", a, source)


def test_same_scope_retraction_requires_new_confirmation_for_past(tmp_path):
    path = tmp_path / "retracted.sqlite3"
    with client_for(path, inventory) as client:
        a = new_conversation(client)
        say(client, a, "Je préfère les renards.")
        say(client, a, DENIAL)
        assert memories(client) == []
        draft, answer = say(client, a, SECOND)[-2:]
        assert "a été retiré" in answer["content"] and len(draft["preference_options"]) == 2
        assert memories(client) == []
        source, _ = say(client, a, draft["preference_options"][0]["message"])[-2:]
        value_source(say(client, new_conversation(client), BEFORE)[-1], "renard", a, source)
        reviews = list_candidate_reviews(path, source_conversation_id=a)
        assert [review["temporal_status"] for review in reviews] == ["retracted", "historical", "current"]
        assert reviews[1]["source_message_id"] == source["id"]


def test_general_conflict_and_contextual_removal_in_new_conversation(tmp_path):
    with client_for(tmp_path / "conflicts.sqlite3", inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        assert "quelle préférence modifier" in say(client, a, "Change cette information.")[-1]["content"]
        assert "Aucun souvenir actif" in say(client, a, "Change le souvenir du chien en chat.")[-1]["content"]
        say(client, a, "Je préfère les chiens.")
        assert "contradictoires" in say(client, a, "Je préfère les chats.")[-1]["content"]
        assert {item["status"] for item in memories(client)} == {"conflicted"}
        assert "pas d’ancienne préférence" in say(client, b, BEFORE)[-1]["content"]
        transition = say(client, a, "Avant je préférais les chiens mais désormais je préfère les chats.")[-2]
        value_source(say(client, b, NOW)[-1], "chat", a, transition)
        assert "supprimé cette préférence" in say(client, b, "Oublie cette information.")[-1]["content"]
        assert "pas de préférence actuelle" in say(client, new_conversation(client), NOW)[-1]["content"]
        assert all(item["status"] != "current" for item in memories(client))


def test_sqlite_failure_rolls_back_reported_pair_and_never_confirms(tmp_path):
    path = tmp_path / "failure.sqlite3"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, FIRST)
        stored = memories(client)
        with closing(connect_existing(path)) as conn, conn:
            conn.execute(f"""
                CREATE TRIGGER deny_answer BEFORE INSERT ON conversation_messages
                WHEN NEW.role = 'assistant' AND NEW.conversation_id = {b}
                BEGIN SELECT RAISE(ABORT, 'test'); END
            """)
        response = send(client, b, SECOND)
        assert response.status_code == 503
        assert "n’a pas pu être confirmée" in response.json()["detail"]
        assert messages(client, b) == [] and memories(client) == stored
        assert len(get_jobs(path)) == 1


def test_simple_liking_does_not_change_a_favorite(tmp_path):
    def fake(request):
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": "Les chats sont attachants."}})
        return inventory(request)

    with client_for(tmp_path / "liking.sqlite3", fake) as client:
        a = new_conversation(client)
        fox, _ = say(client, a, FOX)
        assert say(client, a, "J’aime bien les chats.")[-1]["content"] == "Les chats sont attachants."
        assert say(client, a, "J’aime bien les chats, retiens-le.")[-1]["content"].startswith("Aucun souvenir")
        value_source(say(client, a, FAVORITE)[-1], "renard", a, fox)
        assert len(memories(client)) == 1


def test_legacy_general_as_favorite_is_reclassified_without_rewriting_source(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite3"
    with client_for(path, inventory) as client:
        a = new_conversation(client)
    text = "Finalement, je préfère les chats."
    with monkeypatch.context() as patch, closing(connect_existing(path)) as conn, conn:
        patch.setattr(preferences, "PIPELINE", "0.11")
        source_id = store._insert_message(conn, a, "user", text)
        source = read_source_message(conn, source_id)
        [claim] = parse_claims(text, source["created_at"], legacy=True)
        assert not claim.topic.general
        candidate_id = preferences._save_preference(conn, source, claim, "current")

    with client_for(path, inventory, migrate_preferences=True) as client:
        [reviewed] = memories(client)
        assert reviewed["id"] == candidate_id and reviewed["status"] == "uncertain" and reviewed["general"]
        assert reviewed["source_message_id"] == source_id
        assert "pas de préférence actuelle" in say(client, a, FAVORITE)[-1]["content"]
        assert "pas de préférence actuelle" in say(client, a, NOW)[-1]["content"]
        say(client, a, "Mon animal préféré est le chien.")
    with client_for(path, inventory) as client:
        assert {item["status"] for item in memories(client)} == {"current", "uncertain"}
        assert get_candidate_review(path, candidate_id)["source_content"] == text
