"""Foreground local API/worker/UI stack, preserving .local-data/postgres on stop."""

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path

import httpx
from alembic import command
from alembic.config import Config

from gtm_engine.local_runtime import local_database

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".local-data/stack.json"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "status", "stop"], default="start", nargs="?")
    parser.add_argument("--api-port", type=int, default=8000)
    parser.add_argument("--ui-port", type=int, default=8501)
    args = parser.parse_args()
    if args.action != "start":
        if not STATE.exists():
            print("No native stack state found")
            return
        state = json.loads(STATE.read_text())
        import psutil

        try:
            process = psutil.Process(state["pid"])
            owned = process.create_time() == state["created_at"] and any(
                (Path(process.cwd()) / arg).resolve() == Path(__file__).resolve()
                for arg in process.cmdline()[1:]
                if Path(arg).name == Path(__file__).name
            )
        except psutil.NoSuchProcess:
            owned = False
        if args.action == "stop":
            if owned:
                process.send_signal(signal.SIGTERM)
                print("Requested graceful stop; database data is preserved")
            else:
                print("Recorded stack is no longer running; no process was signalled")
        else:
            print("Supervisor running:", owned)
            try:
                response = httpx.get(
                    f"http://127.0.0.1:{state['api_port']}/ready", timeout=3, trust_env=False
                )
                print("API/database readiness:", response.status_code)
            except httpx.RequestError:
                print("API not reachable")
        return
    os.chdir(ROOT)
    STATE.parent.mkdir(parents=True, exist_ok=True)
    import fasteners

    lock = fasteners.InterProcessLock(str(STATE.parent / "stack.lock"))
    if not lock.acquire(blocking=False):
        raise SystemExit("A native stack already owns this project")
    try:
        for port in (args.api_port, args.ui_port):
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    probe.bind(("127.0.0.1", port))
                except OSError:
                    raise SystemExit(
                        f"Port {port} is occupied; stop its owner or choose another port"
                    ) from None
        stop = threading.Event()
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, lambda *_: stop.set())
        with local_database(ROOT / ".local-data/postgres") as url:
            os.environ["DATABASE_URL"] = url
            command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
            env = dict(os.environ, API_BASE_URL=f"http://127.0.0.1:{args.api_port}")
            processes, logs = [], []
            log_dir = STATE.parent / "logs"
            log_dir.mkdir(exist_ok=True)
            commands = [
                (
                    "api",
                    [
                        sys.executable,
                        "-m",
                        "uvicorn",
                        "gtm_engine.main:app",
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(args.api_port),
                        "--no-access-log",
                    ],
                ),
                ("worker", [sys.executable, "-m", "gtm_engine.worker"]),
                (
                    "ui",
                    [
                        sys.executable,
                        "-m",
                        "streamlit",
                        "run",
                        "ui/app.py",
                        "--server.address",
                        "127.0.0.1",
                        "--server.port",
                        str(args.ui_port),
                        "--browser.gatherUsageStats",
                        "false",
                    ],
                ),
            ]
            try:
                for name, argv in commands:
                    log = (log_dir / f"{name}.log").open("a")
                    logs.append(log)
                    processes.append(subprocess.Popen(argv, env=env, stdout=log, stderr=log))
                import psutil

                STATE.write_text(
                    json.dumps(
                        {
                            "pid": os.getpid(),
                            "created_at": psutil.Process().create_time(),
                            "api_port": args.api_port,
                            "ui_port": args.ui_port,
                        }
                    )
                )
                STATE.chmod(0o600)
                for _ in range(100):
                    try:
                        if (
                            httpx.get(
                                f"http://127.0.0.1:{args.api_port}/ready",
                                timeout=1,
                                trust_env=False,
                            ).status_code
                            == 200
                        ):
                            break
                    except httpx.RequestError:
                        pass
                    if any(process.poll() is not None for process in processes):
                        raise RuntimeError("A service stopped; inspect .local-data/logs")
                    stop.wait(0.1)
                else:
                    raise RuntimeError("API/database did not become ready")
                print(f"Control center: http://localhost:{args.ui_port}", flush=True)
                print(
                    "Persistent database: .local-data/postgres. "
                    "Ctrl-C stops services without removing data",
                    flush=True,
                )
                while not stop.wait(1):
                    if any(process.poll() is not None for process in processes):
                        raise RuntimeError("A service stopped; inspect .local-data/logs")
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.terminate()
                for process in processes:
                    process.wait(timeout=15)
                for log in logs:
                    log.close()
    finally:
        lock.release()


if __name__ == "__main__":
    main()
