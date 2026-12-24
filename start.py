"""DFY OS Zero-Config 1-Click Launcher (start.py).

Usage:
    python start.py               # Boot Hub (127.0.0.1:18766) and open browser
    python start.py --no-browser  # Boot Hub without opening browser (headless/CI)
    DFY_HUB_PORT=18799 python start.py
"""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser

ROOT = pathlib.Path(__file__).resolve().parent


def main() -> int:
    data_logs = ROOT / "data" / "logs"
    data_logs.mkdir(parents=True, exist_ok=True)
    cfg_ex = ROOT / "config" / "modules.example.json"
    cfg = ROOT / "config" / "modules.json"
    if cfg_ex.is_file() and not cfg.exists():
        shutil.copy2(cfg_ex, cfg)

    host = os.environ.get("DFY_HUB_HOST") or "127.0.0.1"
    port = int(os.environ.get("DFY_HUB_PORT") or 18766)
    hub_url = f"http://{host}:{port}/_hub/"
    health_url = f"http://{host}:{port}/_hub/api/telemetry"
    hub_script = ROOT / "src" / "hub" / "dfy_hub.pyw"

    env = os.environ.copy()
    env["DFY_HOME"] = str(ROOT)
    env["DFY_HUB_HOST"] = host
    env["DFY_HUB_PORT"] = str(port)

    print(f"[DFY OS] Starting local Hub on {hub_url} ...")
    proc = subprocess.Popen([sys.executable, str(hub_script)], cwd=str(ROOT / "src" / "hub"), env=env)
    ready = False
    for _ in range(30):
        if proc.poll() is not None:
            print(f"[DFY OS] Hub exited unexpectedly with code {proc.returncode}")
            return proc.returncode or 1
        try:
            with urllib.request.urlopen(health_url, timeout=1.5) as resp:
                if resp.status == 200:
                    ready = True
                    break
        except Exception:
            time.sleep(0.3)

    if not ready:
        print("[DFY OS] Timed out waiting for Hub health endpoint.")
        proc.terminate()
        return 1

    print(f"[DFY OS] Hub is LIVE at {hub_url} (Press Ctrl+C to stop)")
    if "--no-browser" not in sys.argv:
        webbrowser.open(hub_url)
    try:
        return proc.wait()
    except KeyboardInterrupt:
        print("\n[DFY OS] Shutting down Hub cleanly...")
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
