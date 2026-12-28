#!/usr/bin/env python3
"""Launch BeatCut Studio over an iOS-friendly HTTPS tunnel with auto-reconnect and a scannable QR code.

Providers:
  - serveo (default): Uses built-in SSH to serveo.net (*.serveousercontent.com) with a valid
    Let's Encrypt wildcard TLS certificate trusted by iOS Safari. Automatically detects stale
    502 sockets and reconnects cleanly.
  - cloudflared: Uses Cloudflare Quick Tunnel over HTTP/2 (*.trycloudflare.com).
  - localhost.run: Uses built-in SSH to nokey@localhost.run (*.lhr.life).
"""

from __future__ import annotations

import argparse
import io
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
PROVIDER_PATTERNS = {
    "serveo": re.compile(r"https://[a-z0-9.-]+\.(?:serveousercontent\.com|serveo\.net)", re.IGNORECASE),
    "cloudflared": re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE),
    "localhost.run": re.compile(r"https://[a-z0-9.-]+\.lhr\.life", re.IGNORECASE),
}


def find_cloudflared() -> str | None:
    """Locate the cloudflared executable across PATH and common install locations."""
    found = shutil.which("cloudflared")
    if found:
        return found
    candidates = [
        Path.home() / ".local" / "bin" / "cloudflared",
        Path("/usr/local/bin/cloudflared"),
        Path("/opt/homebrew/bin/cloudflared"),
    ]
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    """Return True if a TCP service is accepting connections on host:port."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def render_terminal_qr(url: str, invert: bool = True) -> str:
    """Render a compact Unicode QR code suitable for terminal display."""
    import qrcode

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=1,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)

    buf = io.StringIO()
    qr.print_ascii(out=buf, invert=invert)
    return buf.getvalue()


def save_qr_png(url: str, out_path: Path) -> bool:
    """Save a crisp high-contrast PNG QR code image if Pillow is installed."""
    try:
        import qrcode

        out_path.parent.mkdir(parents=True, exist_ok=True)
        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=12,
            border=4,
        )
        qr.add_data(url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        img.save(out_path)
        return True
    except Exception as exc:
        print(f"[tunnel] Could not save PNG QR code: {exc}", file=sys.stderr, flush=True)
        return False


def print_qr_banner(url: str, provider: str, invert: bool, qr_png: Path | None) -> None:
    """Print the live tunnel URL and a scannable QR code to stdout."""
    line = "=" * 66
    print(f"\n{line}", flush=True)
    print(f"  BeatCut Studio — HTTPS Tunnel Ready ({provider})", flush=True)
    print(f"  URL: {url}", flush=True)
    print("  Scan with your iPhone / phone camera to open:", flush=True)
    print(f"{line}\n", flush=True)
    try:
        print(render_terminal_qr(url, invert=invert), flush=True)
    except ImportError:
        print(
            "[tunnel] 'qrcode' package not installed. Run: pip install qrcode\n",
            file=sys.stderr,
            flush=True,
        )

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "tunnel_url.txt").write_text(url + "\n", encoding="utf-8")

    if qr_png is not None and save_qr_png(url, qr_png):
        print(f"  QR PNG saved to: {qr_png}", flush=True)
    print(f"  Press Ctrl+C to stop the tunnel.\n{line}\n", flush=True)


def start_uvicorn(port: int) -> subprocess.Popen[str]:
    """Start the FastAPI BeatCut Studio server in the background."""
    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "app:app",
        "--host",
        "0.0.0.0",
        "--port",
        str(port),
    ]
    print(f"[tunnel] Starting BeatCut Studio server on port {port}...", flush=True)
    return subprocess.Popen(cmd, cwd=str(BASE_DIR))


def build_tunnel_command(
    provider: str, host: str, port: int, protocol: str, subdomain: str = ""
) -> list[str]:
    """Construct the subprocess command for the selected tunnel provider."""
    if provider == "serveo":
        ssh_bin = shutil.which("ssh")
        if not ssh_bin:
            raise FileNotFoundError("'ssh' was not found on PATH.")
        remote_spec = f"{subdomain}:80:{host}:{port}" if subdomain else f"80:{host}:{port}"
        return [
            ssh_bin,
            "-T",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "TCPKeepAlive=yes",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-o", "ExitOnForwardFailure=yes",
            "-R", remote_spec,
            "serveo.net",
        ]

    if provider == "localhost.run":
        ssh_bin = shutil.which("ssh")
        if not ssh_bin:
            raise FileNotFoundError("'ssh' was not found on PATH.")
        return [
            ssh_bin,
            "-T",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "TCPKeepAlive=yes",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=2",
            "-R", f"80:{host}:{port}",
            "nokey@localhost.run",
        ]

    cloudflared_bin = find_cloudflared()
    if not cloudflared_bin:
        raise FileNotFoundError(
            "'cloudflared' was not found on PATH or ~/.local/bin/cloudflared.\n"
            "Install it from: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"
        )
    return [
        cloudflared_bin,
        "tunnel",
        "--url", f"http://{host}:{port}",
        "--protocol", protocol,
        "--no-autoupdate",
    ]


def terminate_process(proc: subprocess.Popen | None) -> None:
    """Gracefully terminate a child process."""
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    except OSError:
        pass


def _probe_tunnel_url(url: str) -> int:
    """Return HTTP status code (or 0 on connection error) for a lightweight tunnel probe."""
    req = urllib.request.Request(f"{url}/api/llm/status", headers={"User-Agent": "BeatCutHealth/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except Exception:
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Expose BeatCut Studio over HTTPS with a scannable QR code and 502 auto-reconnect."
    )
    parser.add_argument(
        "--provider",
        default="serveo",
        choices=["serveo", "cloudflared", "localhost.run"],
        help="Tunnel provider (default: serveo — Let's Encrypt cert trusted by iOS Safari)",
    )
    parser.add_argument("--port", type=int, default=8000, help="Local BeatCut Studio port (default: 8000)")
    parser.add_argument("--host", default="127.0.0.1", help="Local host to tunnel (default: 127.0.0.1)")
    parser.add_argument(
        "--protocol",
        default="http2",
        choices=["http2", "quic", "auto"],
        help="Cloudflare tunnel transport protocol (only used with --provider cloudflared)",
    )
    parser.add_argument(
        "--no-server",
        action="store_true",
        help="Do not auto-start uvicorn even if the local port is not listening yet",
    )
    parser.add_argument(
        "--no-reconnect",
        action="store_true",
        help="Exit if the tunnel drops or returns 502 instead of automatically reconnecting",
    )
    parser.add_argument(
        "--no-invert",
        action="store_true",
        help="Use standard black-on-white ASCII blocks (better for light-background terminals)",
    )
    parser.add_argument(
        "--qr-png",
        default=str(DATA_DIR / "tunnel_qr.png"),
        help="Path to save a PNG QR code image (pass empty string '' to disable)",
    )
    parser.add_argument("--verbose", action="store_true", help="Print all underlying tunnel log lines")
    args = parser.parse_args()

    try:
        cmd = build_tunnel_command(args.provider, args.host, args.port, args.protocol)
    except FileNotFoundError as exc:
        print(f"[tunnel] Error: {exc}", file=sys.stderr)
        return 1

    stop_event = threading.Event()
    server_proc: subprocess.Popen | None = None
    active_tunnel: list[subprocess.Popen[str] | None] = [None]

    def handle_signal(_signum: int, _frame: object) -> None:
        stop_event.set()
        print("\n[tunnel] Shutting down...", flush=True)
        terminate_process(active_tunnel[0])
        terminate_process(server_proc)
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    try:
        if not args.no_server and not is_port_open(args.host, args.port):
            server_proc = start_uvicorn(args.port)
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                if server_proc.poll() is not None:
                    print("[tunnel] BeatCut Studio server exited unexpectedly.", file=sys.stderr)
                    return 1
                if is_port_open(args.host, args.port):
                    break
                time.sleep(0.35)
        elif is_port_open(args.host, args.port):
            print(f"[tunnel] Found BeatCut Studio already running on {args.host}:{args.port}.", flush=True)

        pattern = PROVIDER_PATTERNS[args.provider]
        qr_png = Path(args.qr_png) if args.qr_png else None

        while not stop_event.is_set():
            print(f"[tunnel] Starting {args.provider} HTTPS tunnel...", flush=True)
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            active_tunnel[0] = proc

            live_url_holder: list[str] = []
            watchdog_stop = threading.Event()

            def watchdog() -> None:
                # Wait for tunnel URL to be established before probing
                for _ in range(40):
                    if watchdog_stop.wait(0.5):
                        return
                    if live_url_holder:
                        break
                if not live_url_holder or args.provider == "cloudflared":
                    return
                bad_streak = 0
                while not watchdog_stop.wait(25.0):
                    if proc.poll() is not None:
                        return
                    # Only treat 502/503 as stale tunnel if local uvicorn is actually alive
                    if not is_port_open(args.host, args.port):
                        continue
                    code = _probe_tunnel_url(live_url_holder[0])
                    if code in (502, 503, 504):
                        bad_streak += 1
                        if bad_streak >= 2:
                            print(
                                f"[tunnel] Detected stale {code} Bad Gateway on {live_url_holder[0]} — reconnecting...",
                                file=sys.stderr,
                                flush=True,
                            )
                            terminate_process(proc)
                            return
                    else:
                        bad_streak = 0

            wd_thread = threading.Thread(target=watchdog, daemon=True)
            if not args.no_reconnect:
                wd_thread.start()

            url_printed = False
            connected_printed = False
            assert proc.stdout is not None
            for line in proc.stdout:
                clean = ANSI_RE.sub("", line)
                if args.verbose:
                    print(line, end="", flush=True)
                elif "ERR " in clean or "Permission denied" in clean or "Connection refused" in clean:
                    print(f"[{args.provider}] {clean.strip()}", file=sys.stderr, flush=True)

                if not url_printed:
                    match = pattern.search(clean)
                    if match:
                        url_printed = True
                        url = match.group(0)
                        live_url_holder.append(url)
                        print_qr_banner(
                            url,
                            provider=args.provider,
                            invert=not args.no_invert,
                            qr_png=qr_png,
                        )
                if args.provider == "cloudflared" and not connected_printed and "Registered tunnel connection" in clean:
                    connected_printed = True
                    print("[tunnel] Cloudflare edge connection registered — ready to scan!", flush=True)

            watchdog_stop.set()
            rc = proc.wait()
            active_tunnel[0] = None

            if stop_event.is_set() or args.no_reconnect:
                return rc
            print(f"[tunnel] Tunnel disconnected (exit {rc}). Reconnecting in 3s...", file=sys.stderr, flush=True)
            time.sleep(3.0)

        return 0
    finally:
        stop_event.set()
        terminate_process(active_tunnel[0])
        terminate_process(server_proc)


if __name__ == "__main__":
    raise SystemExit(main())
