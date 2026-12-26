"""Local test launcher: server + bots + pygame clients on this machine, logs in one folder.

Examples (run from the project root; --host is this machine's LAN IP, printed by the server):
  python -m tools.run_m2 --host 192.168.0.102 --clients 2 --bots 2
  python -m tools.run_m2 --host 192.168.0.102 --clients 0 --bots 4 --seconds 30 --headless
  python -m tools.run_m2 --host 192.168.0.102 --clients 2 --bots 2 --server-arg=--match-seconds=60

Each process writes <log-dir>/<name>.log. Ctrl+C (or --seconds) stops everything;
the server gets a clean Ctrl+Break/SIGINT shutdown.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

SERVER_START_DELAY = 1.5   # give the server time to bind before clients connect
POLL_INTERVAL = 0.5
STOP_TIMEOUT = 10.0
LOG_TAIL_LINES = 60


def start(cmd: list[str], log_dir: Path, name: str, env: dict[str, str] | None = None) -> subprocess.Popen:
    """Start one python -m process in its own process group, output to <name>.out."""
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    out = open(log_dir / f"{name}.out", "w", encoding="utf-8")
    full = [sys.executable, "-m", *cmd, "--log-file", str(log_dir / f"{name}.log")]
    print("  $", " ".join(full[1:]))
    return subprocess.Popen(full, stdout=out, stderr=subprocess.STDOUT, env=env, creationflags=flags,
                            start_new_session=os.name != "nt")


def interrupt(proc: subprocess.Popen) -> None:
    """Ask a process to shut down cleanly (same path as Ctrl+C)."""
    if proc.poll() is None:
        proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)


def main() -> None:
    """Parse args, start everything, wait, stop everything, show the server log tail."""
    parser = argparse.ArgumentParser(description="Run server + bots + clients locally")
    parser.add_argument("--host", required=True, help="this machine's LAN IP (clients connect to it)")
    parser.add_argument("--port", type=int, default=5555)
    parser.add_argument("--clients", type=int, default=2, help="pygame clients to open")
    parser.add_argument("--bots", type=int, default=2)
    parser.add_argument("--bot-role", choices=("mixed", "raider", "fighter", "runner"), default="mixed")
    parser.add_argument("--seconds", type=float, default=0, help="stop after N s (0 = when clients close)")
    parser.add_argument("--headless", action="store_true", help="clients without a window (automated test)")
    parser.add_argument("--log-dir", default="logs/run_m2")
    parser.add_argument("--server-arg", action="append", default=[], help="extra server arg, e.g. --server-arg=--debug")
    args = parser.parse_args()

    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    for old in log_dir.glob("*.*"):
        old.unlink()
    print(f"Logs in {log_dir.resolve()}")
    server = start(["server.server", "--port", str(args.port), *args.server_arg], log_dir, "server")
    time.sleep(SERVER_START_DELAY)
    others: list[subprocess.Popen] = []
    if args.bots:
        others.append(start(["tools.bot_swarm", "--host", args.host, "--port", str(args.port),
                             "--count", str(args.bots), "--role", args.bot_role], log_dir, "bots"))
    env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy") if args.headless else None
    clients = [start(["client.main", "--host", args.host, "--port", str(args.port), "--name", f"Player{i}"],
                     log_dir, f"client{i}", env) for i in range(1, args.clients + 1)]
    others += clients

    started = time.monotonic()
    try:
        while server.poll() is None:
            if args.seconds and time.monotonic() - started >= args.seconds:
                break
            if not args.seconds and clients and all(c.poll() is not None for c in clients):
                break
            time.sleep(POLL_INTERVAL)
    except KeyboardInterrupt:
        pass
    for proc in others:
        interrupt(proc)
    for proc in others:
        try:
            proc.wait(STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
    interrupt(server)
    server.wait(STOP_TIMEOUT)

    lines = (log_dir / "server.log").read_text(encoding="utf-8").splitlines()
    print(f"\n--- last {LOG_TAIL_LINES} lines of {log_dir / 'server.log'} ---")
    print("\n".join(lines[-LOG_TAIL_LINES:]))
    problems = [line for f in log_dir.glob("*.*") for line in f.read_text(encoding="utf-8").splitlines()
                if "Traceback" in line or "| ERROR |" in line]
    print(f"\n{len(problems)} ERROR/Traceback line(s) across all logs" + (":" if problems else ""))
    print("\n".join(problems))


if __name__ == "__main__":
    main()
