"""Mesure une génération locale Ollama avec un prompt fixe et fictif."""

import argparse
import sys
import traceback
from statistics import mean
from time import perf_counter

import httpx

OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
MODEL = "ministral-3:8b"

TEST_MESSAGE = "Explique en deux phrases ce qu'est une API."
WARM_KEEP_ALIVE = "30s"
MAX_RUNS = 10

METRICS = {
    "latency": ("Latence totale (client)", "s"),
    "total_duration": ("Durée totale Ollama", "s"),
    "load_duration": ("Chargement du modèle", "s"),
    "prompt_eval_count": ("Tokens du prompt évalués", "tokens"),
    "prompt_eval_duration": ("Évaluation du prompt", "s"),
    "eval_count": ("Tokens générés", "tokens"),
    "eval_duration": ("Génération", "s"),
    "tokens_per_second": ("Débit de génération", "tokens/s"),
}


def read_count(result, key):
    value = result.get(key)
    # bool est un sous-type de int en Python, mais ce n'est pas une mesure.
    return value if type(value) is int and value >= 0 else None


def read_seconds(result, key):
    nanoseconds = read_count(result, key)
    return nanoseconds / 1e9 if nanoseconds is not None else None


def query_ollama(payload):
    start = perf_counter()

    response = httpx.post(
        OLLAMA_URL,
        json=payload,
        timeout=180.0,
        trust_env=False,
    )

    latency = perf_counter() - start

    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict):
        raise ValueError("la réponse JSON n'est pas un objet")
    if result.get("error"):
        raise ValueError(str(result["error"]))

    return latency, result


def error_message(error):
    if isinstance(error, httpx.ConnectError):
        return f"Ollama est inaccessible à {OLLAMA_URL}. Vérifiez qu'il est lancé."
    if isinstance(error, httpx.TimeoutException):
        return "Délai dépassé pendant la requête Ollama (timeout HTTP de 180 s)."
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status == 404:
            return f"HTTP 404. Vérifiez le modèle {MODEL} avec « ollama list »."
        return f"Ollama a répondu HTTP {status} ({error.response.reason_phrase})."
    if isinstance(error, ValueError):
        return f"Réponse Ollama invalide. {error}"
    return f"Erreur de communication avec Ollama. {error}"


def format_metric(value, unit):
    if value is None:
        return "indisponible"
    if isinstance(value, int):
        return f"{value} {unit}"
    return f"{value:.3f} {unit}"


def run_trial(payload, label, debug):
    print(f"\n{label} [keep_alive={payload['keep_alive']}]", flush=True)
    try:
        latency, result = query_ollama(payload)
    except (httpx.HTTPError, ValueError) as error:
        print(error_message(error), file=sys.stderr)
        if debug:
            traceback.print_exc()
        return None

    eval_count = read_count(result, "eval_count")
    eval_duration = read_seconds(result, "eval_duration")
    tokens_per_second = None
    if eval_count is not None and eval_duration is not None and eval_duration > 0:
        tokens_per_second = eval_count / eval_duration

    metrics = {
        "latency": latency,
        "total_duration": read_seconds(result, "total_duration"),
        "load_duration": read_seconds(result, "load_duration"),
        "prompt_eval_count": read_count(result, "prompt_eval_count"),
        "prompt_eval_duration": read_seconds(result, "prompt_eval_duration"),
        "eval_count": eval_count,
        "eval_duration": eval_duration,
        "tokens_per_second": tokens_per_second,
    }
    reason = result.get("done_reason")
    reason_label = reason if isinstance(reason, str) and reason.strip() else "indisponible"
    print(f"Motif d'arrêt (done_reason) : {reason_label}")
    for key, (name, unit) in METRICS.items():
        print(f"{name} : {format_metric(metrics[key], unit)}")

    message = result.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if reason == "length":
        print("Sortie tronquée par la limite de génération. Essai exclu des moyennes.", file=sys.stderr)
        return None
    if result.get("done") is not True or not isinstance(content, str) or not content.strip():
        print("Sortie incomplète ou sans texte. Essai exclu des moyennes.", file=sys.stderr)
        return None
    return metrics


def print_averages(label, trials):
    print(f"\n{label} — moyennes sur {len(trials)} essai(s) réussi(s)")
    for key, (name, unit) in METRICS.items():
        values = [trial[key] for trial in trials if trial[key] is not None]
        average = mean(values) if values else None
        print(f"{name} : {format_metric(average, unit)} (n={len(values)})")


def main():
    parser = argparse.ArgumentParser(
        description="Mesure les performances de ministral-3:8b sur Ollama en local.",
        epilog=(
            "Le modèle est déchargé après la dernière requête. En série, le maintien "
            "temporaire vise des essais à chaud et le prompt identique peut être mis en cache."
        ),
    )
    parser.add_argument(
        "--runs", type=int, choices=range(1, MAX_RUNS + 1), default=1, metavar="N",
        help=f"nombre d'essais mesurés (1 à {MAX_RUNS}, défaut : 1)",
    )
    parser.add_argument(
        "--warmup", action="store_true",
        help="lance un essai d'échauffement hors moyennes avant la série",
    )
    parser.add_argument(
        "--debug", action="store_true",
        help="affiche aussi la traceback des erreurs HTTP et JSON",
    )
    args = parser.parse_args()

    payload = {
        "model": MODEL,
        "messages": [
            {"role": "user", "content": TEST_MESSAGE}
        ],
        "stream": False,
        "keep_alive": "0s",
        "options": {
            "temperature": 0,
            "num_predict": 128,
            "num_ctx": 4096,
        },
    }

    print(f"Modèle : {MODEL}")
    warm = False
    if args.warmup:
        payload["keep_alive"] = WARM_KEEP_ALIVE
        if run_trial(payload, "Échauffement (hors moyennes)", args.debug) is None:
            print("Échauffement échoué. Série annulée.", file=sys.stderr)
            return 1
        warm = True

    without_warmup = "Sans échauffement confirmé"
    with_warmup = "À chaud (maintien demandé)"
    groups = {without_warmup: [], with_warmup: []}

    for index in range(1, args.runs + 1):
        group = with_warmup if warm else without_warmup
        payload["keep_alive"] = WARM_KEEP_ALIVE if index < args.runs else "0s"
        metrics = run_trial(payload, f"Essai {index}/{args.runs} — {group}", args.debug)
        warm = metrics is not None
        if metrics is not None:
            groups[group].append(metrics)

    successful = sum(len(trials) for trials in groups.values())
    if args.runs > 1:
        print(f"\nEssais réussis : {successful}/{args.runs}")
        for group, trials in groups.items():
            if trials:
                print_averages(group, trials)
    return 0 if successful == args.runs else 1


if __name__ == "__main__":
    sys.exit(main())
