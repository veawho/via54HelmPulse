#!/usr/bin/env python3
"""Standalone launcher for via54HelmPulse (Pulse Analytics :8103 + Leads Bridge CRM :8105)."""
import argparse, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser(description="via54HelmPulse standalone launcher")
    ap.add_argument("--only", default="pulse,leads", help="Comma list: pulse,leads")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    ap.add_argument("--hub-url", default="")
    args = ap.parse_args()
    data = Path(args.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    want = {x.strip() for x in args.only.split(",") if x.strip()}
    procs = []
    if "leads" in want:
        procs.append(subprocess.Popen([sys.executable, str(ROOT / "leads" / "server.py"), "--host", args.host, "--port", "8105", "--db", str(data / "leads.db"), "--hub-url", args.hub_url]))
    if "pulse" in want:
        procs.append(subprocess.Popen([sys.executable, str(ROOT / "pulse" / "server.py"), "--host", args.host, "--port", "8103", "--db", str(data / "pulse.db"), "--hub-url", args.hub_url, "--leads-url", f"http://{args.host}:8105"]))
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        for p in procs:
            p.terminate()


if __name__ == "__main__":
    main()
