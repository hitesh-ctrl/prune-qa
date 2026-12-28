"""Run live tests with one command: starts the mock server and its tunnel, connects account B to them, runs pytest, cleans up.

  python scripts/run_live.py                      every test that uses the mock server (free)
  python scripts/run_live.py -m smoke             any pytest options work
Everything pytest prints is also saved to results.txt, with a dated copy in reports/. Needs `cloudflared` (brew install cloudflared).
"""
from __future__ import annotations

import dataclasses
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mock_upstream import server as mock  # noqa: E402
from prune_qa.config import ROOT, PruneConfig, load_config  # noqa: E402
from scripts import setup_accounts  # noqa: E402

RESULTS = ROOT / "results.txt"
REPORTS = ROOT / "reports"
ADDRESS = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")


class Tunnel:
    """A temporary public address for a port on this machine."""

    def __init__(self, port: int):
        self.lines: list[str] = []
        self.process = subprocess.Popen(["cloudflared", "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        # Keep reading for the whole run: a full pipe would freeze the tunnel.
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.append(line.rstrip())

    def running(self) -> bool:
        return self.process.poll() is None

    def address(self, wait: float = 60) -> str:
        """The address, once the tunnel is connected."""
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and self.running():
            log = "\n".join(self.lines)
            found = ADDRESS.search(log)
            if found and "Registered tunnel connection" in log:
                return found[0]
            time.sleep(0.2)
        sys.exit("The tunnel did not start. cloudflared said:\n" + "\n".join(self.lines[-8:]))

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()


def wait_for_dns(address: str, wait: float = 60) -> None:
    """Ask Cloudflare's DNS directly first. If this machine looks a new name up too early, it can remember it as missing."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            answer = httpx.get("https://1.1.1.1/dns-query", params={"name": httpx.URL(address).host, "type": "A"},
                               headers={"Accept": "application/dns-json"}, timeout=10)
            if answer.json().get("Answer"):
                return
        except (httpx.HTTPError, ValueError):
            time.sleep(10)  # this network blocks it, so just give the address some time
            return
        time.sleep(2)


def connect(config: PruneConfig, address: str, wait: float = 120, pause: float = 5) -> None:
    """Point account B at the tunnel as soon as the mock answers through it."""
    wait_for_dns(address)
    deadline = time.monotonic() + wait
    while problem := setup_accounts.mock_problem(dataclasses.replace(config, mock_upstream_url=address)):
        if time.monotonic() > deadline:
            sys.exit(f"Mock server: {problem}")
        time.sleep(pause)
    setup_accounts.connect_mock(config, address)


def run_pytest(args: list[str], address: str) -> int:
    """Show pytest's output as it comes and keep a copy."""
    process = subprocess.Popen([sys.executable, "-u", "-m", "pytest", *args], cwd=ROOT, text=True,
                               env={**os.environ, "PRUNE_MOCK_UPSTREAM_URL": address}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    with RESULTS.open("w") as saved:
        saved.write(f"{time.strftime('%Y-%m-%d %H:%M:%S %z')}  pytest {' '.join(args)}\n")
        while piece := process.stdout.read(1):
            sys.stdout.write(piece)
            sys.stdout.flush()
            saved.write(piece)
    code = process.wait()
    REPORTS.mkdir(exist_ok=True)
    shutil.copy(RESULTS, REPORTS / time.strftime("live-%Y%m%d-%H%M%S.txt"))
    return code


def main(args: list[str]) -> int:
    config = load_config()
    if not config.mock_admin_token or not config.account_b_unrestricted_key:
        sys.exit("Set PRUNE_MOCK_ADMIN_TOKEN and PRUNE_ACCOUNT_B_UNRESTRICTED_KEY in .env first (see docs/account-setup.md)")
    if not shutil.which("cloudflared"):
        sys.exit("cloudflared is not installed. On a Mac: brew install cloudflared")
    if shutil.which("caffeinate"):  # macOS: stay awake until this script ends
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    server, _ = mock.start(admin_token=config.mock_admin_token)
    tunnel = Tunnel(server.server_address[1])
    try:
        print("Starting the tunnel...", flush=True)
        address = tunnel.address()
        connect(config, address)
        code = run_pytest(args or ["-m", "ollama", "--tb=short"], address)
        if not tunnel.running():
            print("\nThe tunnel closed during the run, so some failures may not be about Prune. Run it again.")
        print(f"\nSaved to {RESULTS.name}")
        return code
    finally:
        tunnel.stop()
        server.shutdown()


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit("\nStopped")
