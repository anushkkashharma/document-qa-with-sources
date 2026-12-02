"""Start the whole system without Docker: API + background worker(s).

    python run.py                 # http://localhost:8000  (login admin / admin)
    python run.py --workers 2 --port 8080 --samples

Ctrl+C stops everything. The worker is a separate process on purpose: indexing
never competes with answering questions, and killing it loses nothing.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default=os.getenv("HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")))
    ap.add_argument("--workers", type=int, default=int(os.getenv("WORKERS", "1")), help="indexing workers")
    ap.add_argument("--samples", action="store_true", help="load the sample documents on first start")
    args = ap.parse_args()

    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    env.setdefault("DATA_DIR", str(ROOT / "data"))
    if args.samples:
        env["SEED_SAMPLES"] = "true"

    procs: list[subprocess.Popen] = []
    for _ in range(max(1, args.workers)):
        procs.append(subprocess.Popen([sys.executable, "-m", "app.worker"], cwd=ROOT, env=env))
    procs.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:create_app", "--factory",
                                   "--host", args.host, "--port", str(args.port)], cwd=ROOT, env=env))
    print(f"\n  Document Q&A is starting on http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}"
          f":{args.port}  (API docs at /docs)\n  Data folder: {env['DATA_DIR']}\n  Press Ctrl+C to stop.\n",
          flush=True)

    def shutdown(*_):
        for p in procs:
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()

    signal.signal(signal.SIGTERM, lambda *_: (shutdown(), sys.exit(0)))
    try:
        while True:
            for p in procs:
                if p.poll() is not None:
                    if p is procs[-1]:
                        print("API server exited - stopping.", flush=True)
                        shutdown()
                        return p.returncode or 1
                    # A crashed worker is simply restarted; its job is picked up again.
                    print("Worker exited - restarting it.", flush=True)
                    procs[procs.index(p)] = subprocess.Popen([sys.executable, "-m", "app.worker"], cwd=ROOT, env=env)
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping…", flush=True)
        shutdown()
        return 0


if __name__ == "__main__":
    sys.exit(main())
