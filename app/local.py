"""Lanceur Windows du chat et de son instance Ollama locale."""

import argparse
import os
import shutil
import signal
import socket
import subprocess
import webbrowser
from contextlib import contextmanager
from pathlib import Path

import httpx
import uvicorn

from app.local_ollama import DEFAULT_NUM_PREDICT, MAX_NUM_PREDICT, MIN_NUM_PREDICT, LocalOllama
from app.local_web import CHAT_HOST, CHAT_PORT, CHAT_URL, ROOT, create_app
from app.memory.chat_migration import mark_chat_version, validate_chat_version


@contextmanager
def start_ollama(data_dir, *, num_predict=DEFAULT_NUM_PREDICT):
    executable = shutil.which("ollama")
    if executable is None and os.name == "nt":
        installed = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe")
        executable = installed if os.path.isfile(installed) else None
    if executable is None:
        print("Ollama est introuvable. L’historique reste disponible.")
        yield None
        return

    with socket.socket() as reservation:
        reservation.bind((CHAT_HOST, 0))
        port = reservation.getsockname()[1]

    environment = os.environ.copy()
    environment.update(
        OLLAMA_HOST=f"{CHAT_HOST}:{port}", OLLAMA_NO_CLOUD="1",
        OLLAMA_NOPRUNE="1", OLLAMA_DEBUG="0", OLLAMA_DEBUG_LOG_REQUESTS="0",
    )
    log = data_dir / "ollama-local.log"
    process_options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
    with log.open("wb") as output:
        try:
            process = subprocess.Popen(
                [executable, "serve"], env=environment, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, **process_options,
            )
        except OSError:
            print("Ollama n’a pas démarré. L’historique reste disponible.")
            yield None
            return
        print(f"Ollama local · journal de démarrage dans {log}")
        try:
            with httpx.Client(
                base_url=f"http://{CHAT_HOST}:{port}", trust_env=False,
                timeout=httpx.Timeout(120, connect=3),
            ) as client:
                yield LocalOllama(client, num_predict=num_predict)
        finally:
            if process.poll() is None:
                try:
                    if os.name == "nt":
                        # Ollama démarre des processus d’inférence distincts sous Windows.
                        subprocess.run(
                            ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW, timeout=5, check=False,
                        )
                    else:
                        process.terminate()
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    process.kill()
                    process.wait()


class BrowserServer(uvicorn.Server):
    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started:
            webbrowser.open(CHAT_URL)


def default_chat_database() -> Path:
    local_data = os.environ.get("LOCALAPPDATA")
    return (Path(local_data) if local_data else Path.home() / ".local" / "share") / "DoubleNumerique" / "mvp-chat.sqlite3"


def main() -> int:
    parser = argparse.ArgumentParser(description="Démarre le chat local Double Numérique.")
    parser.add_argument("--no-browser", action="store_true", help="N’ouvre pas le navigateur automatiquement.")
    parser.add_argument("--num-predict", type=int, default=DEFAULT_NUM_PREDICT, help="Budget de jetons par réponse.")
    parser.add_argument("--db-path", type=Path, help="Base SQLite locale.")
    parser.add_argument("--memory-proposals", action="store_true",
                        help="File d’interprétation contextuelle à traiter manuellement dans le chat.")
    args = parser.parse_args()
    if args.memory_proposals and args.db_path is None:
        parser.error("--memory-proposals exige un --db-path explicite pour la base à tester.")
    if not MIN_NUM_PREDICT <= args.num_predict <= MAX_NUM_PREDICT:
        parser.error(f"--num-predict doit être compris entre {MIN_NUM_PREDICT} et {MAX_NUM_PREDICT}.")
    if os.name == "nt":
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    default_path = default_chat_database()
    legacy_path = ROOT / "data" / "mvp-chat.sqlite3"
    if args.db_path is None and not default_path.exists() and legacy_path.is_file():
        parser.error("Une base existe dans le dépôt. Voir la procédure de sauvegarde et de migration dans le README.")
    db_path = (args.db_path or default_path).resolve()
    storage_dirs = (default_path.parent, legacy_path.parent, Path.home() / "DoubleNumeriqueData")
    if args.memory_proposals and any(db_path.is_relative_to(folder.resolve()) for folder in storage_dirs):
        parser.error("Utilise une base de test ou une copie sauvegardée pour --memory-proposals.")
    if db_path.exists() and not validate_chat_version(db_path):
        parser.error("Cette base exige une migration explicite sur copie. Consulte le README.")
    data_dir = db_path.parent
    with socket.socket() as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind((CHAT_HOST, CHAT_PORT))
        except OSError:
            print(f"Impossible d’ouvrir {CHAT_URL}. Vérifiez si le chat est déjà lancé.")
            return 1

        data_dir.mkdir(parents=True, exist_ok=True)
        with start_ollama(data_dir, num_predict=args.num_predict) as ollama:
            app = create_app(db_path, ollama, memory_proposals=args.memory_proposals)
            mark_chat_version(db_path)
            config = uvicorn.Config(app, host=CHAT_HOST, port=CHAT_PORT, access_log=False, proxy_headers=False)
            server_type = uvicorn.Server if args.no_browser else BrowserServer
            print(f"Double Numérique · {CHAT_URL} · Ctrl+C pour arrêter", flush=True)
            try:
                server_type(config).run(sockets=[listener])
            except KeyboardInterrupt:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
