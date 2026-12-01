"""Start one loopback API and one isolated Streamlit process on Windows."""

import argparse
import os
import signal
import socket
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep

import httpx
import uvicorn

from contextguard.application import v1_settings
from contextguard.contracts import ModelError

from .startup import ROOT


HOST = "127.0.0.1"


def check_port(port):
    with socket.socket() as sock:
        sock.bind((HOST, port))


def ready(path, alive, deadline):
    with httpx.Client(timeout=1, trust_env=False) as client:
        while monotonic() < deadline and alive():
            try:
                if client.get(path).status_code == 200:
                    return True
            except httpx.RequestError:
                pass
            sleep(0.3)
    return False


def load_model_config():
    path = ROOT / ".env"
    if path.is_file():
        # The repo uses simple KEY=VALUE entries. Only backend model settings are loaded.
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, separator, value = line.strip().partition("=")
            if separator and key.startswith("CONTEXTGUARD_LLM_"):
                value = value.strip()
                if len(value) >= 2 and value[0] in {"'", '"'} and value[0] == value[-1]:
                    value = value[1:-1]
                os.environ.setdefault(key, value)
    v1_settings()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-port", type=int, default=8765)
    parser.add_argument("--web-port", type=int, default=8501)
    parser.add_argument("--workspace", default="web-demo")
    parser.add_argument("--max-requests", type=int, default=100, choices=range(1, 101))
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--fake-governance", action="store_true")
    args = parser.parse_args()
    if args.api_port == args.web_port or any(not 1024 <= p <= 65535 for p in (args.api_port, args.web_port)):
        parser.error("choose two distinct unprivileged loopback ports")
    if args.fake_governance and not args.offline:
        parser.error("fake governance requires offline mode")
    if not args.workspace.startswith("web-demo") or any(not (x.isalnum() or x in "_-") for x in args.workspace):
        parser.error("workspace must be an independent results/web-demo* directory")
    try:
        check_port(args.api_port)
        check_port(args.web_port)
        import fastapi, streamlit, qdrant_client, sentence_transformers  # noqa: F401
        if not args.offline:
            load_model_config()
    except ImportError:
        parser.exit(2, "Install the locked retrieval, embedding, and web extras first.\n")
    except (OSError, ModelError):
        parser.exit(2, "Check local ports and backend ModelScope configuration.\n")
    os.environ.update(
        CONTEXTGUARD_WEB_OFFLINE=str(int(args.offline)),
        CONTEXTGUARD_WEB_FAKE_GOVERNANCE=str(int(args.fake_governance)),
        CONTEXTGUARD_WEB_WORKSPACE=str(ROOT / "results" / args.workspace),
        CONTEXTGUARD_WEB_MAX_REQUESTS=str(args.max_requests),
    )
    api = uvicorn.Server(uvicorn.Config("app.api:app", host=HOST, port=args.api_port, access_log=False))
    worker = Thread(target=api.run, name="contextguard-api")
    frontend = None
    interrupted = False

    def stop(*_):
        nonlocal interrupted
        interrupted = True
        api.should_exit = True

    signal.signal(signal.SIGINT, stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, stop)
    print("Starting ContextGuard API and opening the knowledge indexes…", flush=True)
    worker.start()
    try:
        if not ready(f"http://{HOST}:{args.api_port}/health", lambda: worker.is_alive() and not interrupted,
                     monotonic() + 300):
            return 0 if interrupted else 2
        environment = {key: value for key, value in os.environ.items() if not key.startswith("CONTEXTGUARD_LLM_")}
        environment["CONTEXTGUARD_WEB_API_PORT"] = str(args.api_port)
        frontend = subprocess.Popen(
            [sys.executable, "-m", "streamlit", "run", "app/ui.py",
             "--server.address", HOST, "--server.port", str(args.web_port), "--server.headless", "true",
             "--browser.gatherUsageStats", "false", "--client.toolbarMode", "minimal",
             "--theme.base", "light", "--theme.primaryColor", "#245eaa"],
            cwd=ROOT, env=environment, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        if not ready(f"http://{HOST}:{args.web_port}/_stcore/health",
                     lambda: frontend.poll() is None and worker.is_alive() and not interrupted, monotonic() + 45):
            return 0 if interrupted else 2
        print(f"ContextGuard http://{HOST}:{args.web_port}  |  API http://{HOST}:{args.api_port}  |  Ctrl+C to stop",
              flush=True)
        while not interrupted and worker.is_alive() and frontend.poll() is None:
            sleep(0.4)
        return 0 if interrupted else 2
    finally:
        api.should_exit = True
        if frontend is not None and frontend.poll() is None:
            frontend.terminate()
            frontend.wait(timeout=10)
        worker.join()


if __name__ == "__main__":
    sys.exit(main())
