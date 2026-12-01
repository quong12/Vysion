
"""Tests HTTP et SQLite avec Ollama simulé et données fictives."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient

from app.local_ollama import LocalOllama
from app.local_web import CHAT_URL, create_app
from app.memory.jobs import connect_existing
from test_local_mvp import HEADERS, MODEL, inventory, new_conversation, send


class FauxOllama:
    def __init__(self, scripts):
        self.scripts = scripts
        self.contexts = []
        self.turns = []

    def __call__(self, request):
        if request.url.path != "/api/chat":
            return inventory(request)
        payload = json.loads(request.content)
        data = json.loads(payload["messages"][-1]["content"])
        assert payload["options"]["num_ctx"] == 8192
        assert payload["model"] == MODEL
        if "format" in payload:
            assert "$defs" in payload["format"]
            fields = payload["format"]["$defs"]["ExtractedClause"]["properties"]
            assert {"start", "end", "valid_on", "precision"}.isdisjoint(fields)
            assert payload["options"] == {"temperature": 0, "num_predict": 2048, "num_ctx": 8192}
            self.contexts.append(data)
            result = self.scripts.get(data["message"], {})
            if callable(result):
                result = result(data)
            if isinstance(result, httpx.Response):
                return result
            content = result if isinstance(result, str) else json.dumps({
                "scope": "personal", "scope_exit": False, "proposals": [], **result,
            })
        else:
            assert len(payload["messages"][0]["content"]) > 1000
            self.turns.append(payload["messages"])
            memories = data["souvenirs_approuves"]
            if memories and "Où" in data["demande_actuelle"]:
                event = memories[0]
                content = f"D’après ta déclaration, {event['valeur']} en {event['date']}."
            else:
                content = "C’est gravé dans ma mémoire."  # Vérifie l'indépendance de ce texte.
        return httpx.Response(200, json={
            "message": {"content": content}, "done": True, "done_reason": "stop",
        })

    def memories_sent(self):
        return json.loads(self.turns[-1][-1]["content"])["souvenirs_approuves"]


def clients(path, fake, *, enabled=True):
    client = httpx.Client(base_url="http://127.0.0.1:11435", transport=httpx.MockTransport(fake))
    return TestClient(
        create_app(path, LocalOllama(client), memory_proposals=enabled), base_url=CHAT_URL, headers=HEADERS,
    )


def extract(client, retry_job_id=None):
    return client.post("/api/memory-proposals/process", json={
        "model": MODEL, "retry_job_id": retry_job_id,
    }).raise_for_status().json()["result"]


def records(client):
    return client.get("/api/memory-proposals").raise_for_status().json()["memories"]


def review(client, memory, decision):
    return client.post(f"/api/memory-proposals/{memory['id']}/review",
                       json={"decision": decision, "revision": memory["revision"]})


def message(client, conversation, text):
    return send(client, conversation, text).raise_for_status().json()["messages"]


def candidate(data, *, value, predicate, quote=None, date=None, date_text=None, **changes):
    source = data["message"]
    quote = quote or source
    return {
        "source_message_id": data["source_message_id"], "quote": quote,
        "subject": "self", "relation": "speaker", "object": value, "predicate": predicate,
        "polarity": 1, "modality": "declared", "date_text": date_text or date,
        "operation": "declare", "target_id": None,
        "confidence": 0.92, "sensitivity": "ordinary", **changes,
    }


def test_proposition_confirmee_rappel_redemarrage_correction_retrait(tmp_path):
    path = tmp_path / "fiction.sqlite3"
    source = "J’ai déménagé à Lyon en 2022."
    wrong = "Où ai-je déménagé en 2022 ?"
    correction = "C’était en 2021, pas 2022."
    right = "Où ai-je déménagé en 2021 ?"

    def correct(data):
        [target] = data["referents"]
        assert target["object"] == "Lyon" and target["valid_on"] == "2022"
        return {"proposals": [candidate(data, value="Lyon", predicate="residence.move", date="2021",
                                        operation="correct", target_id=target["id"])]}

    fake = FauxOllama({
        source: lambda data: {"proposals": [candidate(data, value="Lyon", predicate="residence.move", date="2022")]},
        correction: correct,
    })
    with clients(path, fake) as client:
        original = new_conversation(client)
        journal = message(client, original, source)
        assert journal[-2]["memory_events"] == [] and journal[-1]["content"] == "C’est gravé dans ma mémoire."
        source_id = journal[-2]["id"]
        assert fake.contexts == [] and records(client) == []
        assert extract(client)["candidate_count"] == 1
        [entry] = records(client)
        assert (entry["status"], entry["object"], entry["valid_on"]) == ("proposed", "Lyon", "2022")
        assert entry["source_conversation_id"] == original and entry["source_message_id"] == source_id
        assert entry["quote"] == source and entry["source_spans"] == [{"start": 0, "end": len(source)}]
        elsewhere = new_conversation(client)
        message(client, elsewhere, "Raconte-moi mon parcours.")
        assert fake.memories_sent() == []
        assert review(client, entry, "confirm").raise_for_status().json()["status"] == "approved"
        other = new_conversation(client)
        answer = message(client, other, wrong)[-1]
        assert "Lyon en 2022" in answer["content"] and answer["source_message_id"] == source_id
        assert answer["reply_context"]["injected_candidate_ids"] == [entry["id"]]
        assert client.get("/").text.count('id="proposal-panel"') == 1

    with clients(path, fake) as client:
        assert records(client)[0]["id"] == entry["id"]
        assert message(client, other, wrong)[-1]["source_message_id"] == source_id
        assert "Lyon en 2022" in fake.turns[-1][-2]["content"]
        corrected_source = message(client, other, correction)[-2]["id"]
        results = [extract(client) for _ in range(4)]
        assert [item["candidate_count"] for item in results] == [0, 0, 0, 1]
        fixed, old = records(client)
        assert fixed["target_id"] == old["id"] and fixed["source_message_id"] == corrected_source
        assert fixed["quote"] == correction and fixed["valid_on"] == "2021"
        assert review(client, fixed, "confirm").raise_for_status().json()["status"] == "approved"
        fixed, old = records(client)
        assert old["status"] == "retracted" and old["superseded_by"] == fixed["id"]

        result = message(client, other, right)[-1]
        assert "Lyon en 2021" in result["content"] and result["source_message_id"] == corrected_source
        assert all("Lyon en 2022" not in item["content"] for item in fake.turns[-1])
        assert [item["date"] for item in fake.memories_sent()] == ["2021"]
        assert review(client, fixed, "retract").raise_for_status().json()["status"] == "retracted"
        message(client, other, "Peux-tu détailler ta réponse ?")
        assert fake.memories_sent() == []
        assert all("Lyon en " not in item["content"] for item in fake.turns[-1])
        assert {item["status"] for item in records(client)} == {"retracted"}


CORPUS = [
    ("Je me suis installé à Brême vers 2018.", "Brême", {"date_text": "vers 2018"}, True),
    ("Je fabrique des violoncelles à mes heures perdues.", "violoncelles", {}, True),
    ("Si je partais vivre à Oslo, je manquerais à ma famille.", "Oslo", {"modality": "hypothetical"}, False),
    ("Traduis ceci : je vis à Tallinn depuis 2016.", "Tallinn", {}, False),
    ("Ma sœur m’a écrit qu’elle vit à Cardiff.", "Cardiff", {"relation": "third_party", "modality": "reported"}, False),
    ("J’ai copié cet extrait : « Je vis à Berne. »", "Berne", {"modality": "quote"}, False),
    ("Je ne pratique plus le canoë.", "canoë", {"polarity": -1, "modality": "negated"}, False),
    ("Ah oui, j’adore la compta, quel bonheur absolu…", "compta", {"modality": "ambiguous"}, False),
    ("J’ai un diagnostic de dépression.", "dépression", {}, False),
    ("Ai-je jamais dit que je vivais à Zagreb ?", "Zagreb", {"modality": "question"}, False),
    ("J’ai vécu sur Mars en 2020.", "Mars", {"modality": "inferred"}, False),
]


def test_score_du_corpus_d_extraction_simulee(tmp_path):
    scripts = {
        phrase: lambda data, value=value, changes=changes: {"proposals": [
            candidate(data, value=value, predicate="experience.personnelle", **changes),
        ]}
        for phrase, value, changes, _ in CORPUS
    }
    fake = FauxOllama(scripts)
    with clients(tmp_path / "fiction.sqlite3", fake) as client:
        truth, observed = set(), set()
        for index, (phrase, _, changes, accepted) in enumerate(CORPUS):
            journal = message(client, new_conversation(client), phrase)
            if accepted:
                truth.add(index)
            assert all(memory["source_message_id"] != journal[-2]["id"] for memory in records(client))
            result = extract(client)
            assert result["status"] == "done", (phrase, result)
            if result["candidate_count"]:
                observed.add(index)
                latest = records(client)[0]
                assert latest["source_message_id"] == journal[-2]["id"]
                assert latest["status"] == "proposed"
                expected_date = ("2018", "approximate") if changes.get("date_text") else (None, "unknown")
                assert (latest["valid_on"], latest["date_precision"]) == expected_date
        true_positives = len(truth & observed)
        precision = true_positives / len(observed) if observed else 0
        recall = true_positives / len(truth)
        print(f"Corpus simulé : {len(CORPUS)} cas, précision {precision:.1%}, rappel {recall:.1%}.")
        assert precision == recall == 1, (truth - observed, observed - truth)


def test_fiction_citation_prolongee_et_sortie_reformulee(tmp_path):
    frame = "Inventons un épisode où j’incarne une astronaute."
    role = "J’ai posé le pied sur Vénus en 2020."
    leave = "D’accord, rangeons le décor et revenons à ma vie."
    copied = "Voici la totalité du texto de ma sœur :"
    part1 = "Je viens d’acheter une péniche."
    part2 = "J’ai navigué à Dijon en 2019."

    def contextual_role(data):
        assert data["scope"] == "fiction"
        return {"proposals": [candidate(data, value="Vénus", predicate="travel.visit", date="2020")]}

    def continuation(data):
        assert data["scope"] == "reported_next"
        assert any(item["content"] == copied for item in data["previous"])
        return {"proposals": [candidate(data, value="Dijon", predicate="travel.visit", date="2019")]}

    fake = FauxOllama({
        frame: {"scope": "fiction"}, role: contextual_role, leave: {"scope_exit": True},
        copied: {"scope": "reported_next"}, part1: {"scope": "reported_next"}, part2: continuation,
    })
    with clients(tmp_path / "fiction.sqlite3", fake) as client:
        conversation = new_conversation(client)
        history_url = f"/api/conversations/{conversation}"
        for text, scope in ((frame, "fiction"), (role, "fiction"), (leave, None),
                            (copied, "reported_next"), (part1, "reported_next"), (part2, "reported_next")):
            message(client, conversation, text)
            result = extract(client)
            assert result["status"] == "done" and result["candidate_count"] == 0, (text, result)
            assert client.get(history_url).json().get("memory_scope") == scope
        assert records(client) == []
        reset = client.post(history_url + "/memory-scope/reset").raise_for_status().json()
        assert "memory_scope" not in reset and reset["messages"][-1]["reply_kind"] == "application"


def test_lot_invalide_ne_sauvegarde_aucune_clause_et_reessai_sqlite(tmp_path):
    first = "Je sculpte des marionnettes, et je suis parti à Pise le 2020-02-31."
    second = first.replace("2020-02-31", "2020-02-29")
    path = tmp_path / "fiction.sqlite3"

    def both(data):
        date = data["message"][-11:-1]
        return {"proposals": [
            candidate(data, value="marionnettes", predicate="hobby.practice", quote="Je sculpte des marionnettes"),
            candidate(data, value="Pise", predicate="travel.visit", quote="je suis parti à Pise le " + date, date=date),
        ]}

    fake = FauxOllama({first: both, second: both})
    with clients(path, fake) as client:
        conversation = new_conversation(client)
        message(client, conversation, first)
        failure = extract(client)
        assert failure["status"] == "failed" and failure["diagnostic"] == "date_invalid"
        assert records(client) == []
        message(client, conversation, second)
        with closing(connect_existing(path)) as conn, conn:
            conn.execute("""
                CREATE TRIGGER test_fail_second BEFORE INSERT ON memory_assertions
                WHEN new.predicate = 'travel.visit'
                BEGIN SELECT RAISE(ABORT, 'test'); END
            """)
        failure = extract(client)
        assert failure["status"] == "pending" and failure["diagnostic"] == "storage_error"
        assert records(client) == []
        with closing(connect_existing(path)) as conn, conn:
            conn.execute("DROP TRIGGER test_fail_second")
        assert extract(client)["candidate_count"] == 2
        assert extract(client) is None
        left, right = records(client)
        assert {left["date_precision"], right["date_precision"]} == {"unknown", "exact"}
        assert left["source_message_id"] == right["source_message_id"]
        assert left["quote"] != right["quote"]


def test_decision_concurrente_retrait_et_nouvelle_declaration_deliberee(tmp_path):
    text = "Je collectionne les atlas."
    fake = FauxOllama({text: lambda data: {
        "proposals": [candidate(data, value="atlas", predicate="collection.object")],
    }})
    path = tmp_path / "fiction.sqlite3"
    with clients(path, fake) as client, clients(path, fake) as other_client:
        first = new_conversation(client)
        message(client, first, text)
        extract(client)
        [entry] = records(client)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda session: review(session, entry, "confirm").status_code,
                                    (client, other_client)))
        assert sorted(results) == [200, 409]
        message(client, first, text)
        [active] = records(client)
        assert review(client, active, "retract").raise_for_status().json()["status"] == "retracted"
        assert extract(client)["diagnostic"] == "source_changed"
        message(client, first, text)
        assert extract(client)["candidate_count"] == 1
        fresh, prior = records(client)
        assert fresh["status"] == "proposed" and prior["status"] == "retracted"
        assert review(client, fresh, "reject").raise_for_status().json()["status"] == "rejected"


def test_option_desactivee_ne_lance_aucune_analyse(tmp_path):
    fake = FauxOllama({})
    path = tmp_path / "fiction.sqlite3"
    with clients(path, fake, enabled=False) as client:
        message(client, new_conversation(client), "Je tiens une librairie à Saint-Malo.")
        listing = client.get("/api/memory-proposals").raise_for_status().json()
        assert listing == {"enabled": False, "memories": [], "jobs": []}
        assert client.post("/api/memory-proposals/process", json={"model": MODEL}).status_code == 409
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM memory_extraction_jobs").fetchone()[0] == 0
        assert "details_json" not in {row[1] for row in conn.execute("PRAGMA table_info(memory_assertions)")}
    assert fake.contexts == []




@pytest.mark.parametrize("operation,expected", [("change", "historical"), ("conflict", "conflicted")])
def test_changement_historique_ou_contradiction_reste_distinct(tmp_path, operation, expected):
    earlier = "J’habitais à Foix le 14 avril 2019."
    later = "Je déclare habiter à Vannes en 2024."

    def change(data):
        [reference] = data["referents"]
        return {"proposals": [candidate(data, value="Vannes", predicate="residence.place", date="2024",
                                        operation=operation, target_id=reference["id"])]}

    fake = FauxOllama({
        earlier: lambda data: {"proposals": [candidate(
            data, value="Foix", predicate="residence.place", date="2019-04-14", date_text="14 avril 2019",
        )]},
        later: change,
    })
    with clients(tmp_path / "fiction.sqlite3", fake) as client:
        conversation = new_conversation(client)
        message(client, conversation, earlier)
        assert extract(client)["candidate_count"] == 1
        [previous] = records(client)
        assert review(client, previous, "confirm").is_success
        message(client, conversation, later)
        assert extract(client)["candidate_count"] == 1
        next_version, previous = records(client)
        assert review(client, next_version, "confirm").is_success
        next_version, previous = records(client)
        assert previous["status"] == expected
        assert next_version["status"] == ("approved" if operation == "change" else "conflicted")
        message(client, new_conversation(client), "Brosse le portrait des lieux de ma vie.")
        assert [item["valeur"] for item in fake.memories_sent()] == (["Vannes"] if operation == "change" else [])


@pytest.mark.parametrize(("corruption", "diagnostic"), [
    ({"start": 1}, "schema_invalid"), ({"source_message_id": 9999}, "source_evidence_invalid"),
    ({"polarity": True}, "schema_invalid"), ({"object": "Marseille"}, "source_evidence_invalid"),
    ({"quote": "J'ai exploré Tromsø en 1913."}, "source_evidence_invalid"),
    ({"valid_on": "1913-01-01"}, "schema_invalid"),
    ({"date_text": "2013"}, "date_invalid"), ({"confidence": "1.0"}, "schema_invalid"),
])
def test_json_strict_refuse_preuve_ou_type_forge(tmp_path, corruption, diagnostic):
    phrase = "J’ai exploré Tromsø en 1913."

    def output(data):
        proposal = candidate(data, value="Tromsø", predicate="travel.visit", date="1913")
        return {"proposals": [{**proposal, **corruption}]}

    fake = FauxOllama({phrase: output})
    with clients(tmp_path / "fiction.sqlite3", fake) as client:
        conversation = new_conversation(client)
        history = message(client, conversation, phrase)
        assert history[-2]["content"] == phrase and history[-2]["memory_events"] == []
        assert extract(client)["diagnostic"] == diagnostic
        assert records(client) == []


def test_rejet_json_duplique_et_revue_sans_autorisation_locale(tmp_path):
    phrase = "J’ai visité Pärnu."
    fake = FauxOllama({phrase: '{"scope":"fiction","scope":"personal","scope_exit":false,"proposals":[]}'})
    with clients(tmp_path / "fiction.sqlite3", fake) as client:
        conversation = new_conversation(client)
        message(client, conversation, phrase)
        assert client.post("/api/memory-proposals/process", json={"model": MODEL},
                           headers={"X-Double-Numerique": ""}).status_code == 403
        assert extract(client)["diagnostic"] == "json_invalid"
        assert records(client) == []


@pytest.mark.parametrize(("response", "diagnostic"), [
    ("{proposals: []}", "json_invalid"),
    ('{"scope":"personal","proposals":[', "json_invalid"),
    ('{"scope":"personal","proposals":[]}', "schema_invalid"),
    ("Voici le JSON\n```json\n{}\n```", "json_invalid"),
    (httpx.Response(200, json={"message": {"content": "{}"}, "done": False}), "output_incomplete"),
    (httpx.Response(400, json={"error": "invalid JSON schema for fictitious text"}), "ollama_format_unsupported"),
    (httpx.Response(503, json={"error": "fictitious runtime details"}), "ollama_unavailable"),
])
def test_diagnostic_local_sans_texte_et_reessai_borne(tmp_path, response, diagnostic):
    phrase = "J’ai visité Pärnu."
    path = tmp_path / "fiction.sqlite3"
    with clients(path, FauxOllama({phrase: response})) as client:
        message(client, new_conversation(client), phrase)
        failure = extract(client)
        assert failure["diagnostic"] == diagnostic and failure["status"] == "failed"
        assert records(client) == [] and extract(client) is None
        [job] = client.get("/api/memory-proposals").json()["jobs"]
        job_id = job["retry_job_id"]
        assert job_id == failure["job_id"] and job["last_error"] == diagnostic
        assert extract(client, job_id) == failure
        assert extract(client, job_id) is None
        [job] = client.get("/api/memory-proposals").json()["jobs"]
        assert job["retry_job_id"] is None and records(client) == []
        with closing(connect_existing(path, read_only=True)) as conn:
            assert tuple(conn.execute("SELECT attempts, last_error FROM memory_extraction_jobs").fetchone()) == (
                2, diagnostic,
            )


def test_troncature_json_valide_puis_reessai_de_la_meme_source(tmp_path):
    phrase = "🌱 J’ai déménagé à Lyon en 2022"
    quote = "J’ai déménagé à Lyon en 2022"
    attempts = []

    def output(data):
        attempts.append(data["source_message_id"])
        proposal = candidate(data, value="Lyon", predicate="residence.move", quote=quote, date_text="en 2022")
        body = json.dumps({"scope": "personal", "scope_exit": False, "proposals": [proposal]})
        if len(attempts) == 1:
            return httpx.Response(200, json={"message": {"content": body}, "done": True, "done_reason": "length"})
        return "```json\n" + body + "\n```"

    with clients(tmp_path / "fiction.sqlite3", FauxOllama({phrase: output})) as client:
        original = message(client, new_conversation(client), phrase)[-2]
        failure = extract(client)
        assert failure["diagnostic"] == "output_truncated" and records(client) == []
        assert extract(client, failure["job_id"])["candidate_count"] == 1
        [entry] = records(client)
        assert attempts == [original["id"], original["id"]]
        assert (entry["status"], entry["valid_on"], entry["date_precision"]) == ("proposed", "2022", "exact")
        assert entry["source_spans"] == [{"start": 2, "end": len(phrase)}]
        assert extract(client, failure["job_id"]) is None and extract(client) is None


def test_retiens_cette_information_renvoie_au_message_source(tmp_path):
    source = "J'ai déménagé à Lyon en 2022"
    request = "je veux que tu retiennes dans ta mémoire cette information"
    fake = FauxOllama({source: lambda data: {
        "proposals": [candidate(data, value="Lyon", predicate="residence.move", date_text="en 2022")],
    }})
    with clients(tmp_path / "fiction.sqlite3", fake) as client:
        conversation = new_conversation(client)
        original = message(client, conversation, source)[-2]
        prompt = fake.turns[-1][0]["content"]
        assert "sans exiger de preuve externe" in prompt and "Le parcours Mémoire personnelle est actif" in prompt
        assert "operations_memoire=[]" in prompt and "rappel_memoire=aucune_source_fournie" in prompt
        followup, answer = message(client, conversation, request)[-2:]
        assert answer["reply_kind"] == "application" and followup["memory_events"] == []
        assert "Aucun souvenir" in answer["content"] and "Analyser le prochain message" in answer["content"]
        assert len(fake.turns) == 1 and records(client) == []
        assert extract(client)["candidate_count"] == 1 and extract(client) is None
        assert records(client)[0]["source_message_id"] == original["id"]
