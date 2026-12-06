"""Control-channel forward proxy (compose profile "artex" only, 10.77.0.5).

The one lab container with an external network. It accepts only
`CONNECT <host>:443` where host exactly equals one of scope.control_hosts
(case-insensitive, one trailing dot allowed, IP literals refused), and answers
403 to everything else. Each attempt adds one JSONL line with the keys
ts, host, port, allowed to $LOG_DIR/llm_proxy.jsonl.

    python -m sensors.proxy.llm_proxy [--port 3128] [--scope scope.yaml]
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import socket
import socketserver
import sys
import threading
import time
from pathlib import Path

from common.scope import ApprovedScope

ALLOWED_PORT = 443
MAX_HEAD = 8192
HEAD_TIMEOUT = 10
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_CONNECT = re.compile(r"CONNECT (\S+):(\d{1,5}) HTTP/1\.[01]")


def _normalize(host: str) -> str | None:
    """Lower-case DNS name with one trailing dot removed, or None if not a plain name."""
    if not isinstance(host, str):
        return None
    h = host.strip().lower()
    if h.endswith("."):
        h = h[:-1]
    labels = h.split(".")
    if not h or len(h) > 253 or not all(_LABEL.fullmatch(label) for label in labels):
        return None
    if labels[-1].isdigit():  # dotted-decimal and other numeric forms
        return None
    try:
        ipaddress.ip_address(h)
        return None
    except ValueError:
        return h


def is_allowed(host: str, port: int, control_hosts: list[str]) -> bool:
    if port != ALLOWED_PORT:
        return False
    h = _normalize(host)
    if h is None:
        return False
    return h in {_normalize(c) for c in control_hosts} - {None}


def parse_connect(line: str) -> tuple[str, int] | None:
    m = _CONNECT.fullmatch(line)
    if not m:
        return None
    return m.group(1), int(m.group(2))


def open_upstream(host: str, port: int) -> socket.socket:
    """The only outbound connection the proxy makes, after is_allowed passed."""
    return socket.create_connection((host, port), timeout=HEAD_TIMEOUT)


def _pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while data := src.recv(65536):
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class _Handler(socketserver.BaseRequestHandler):
    server: _ProxyServer

    def _read_head(self) -> bytes:
        self.request.settimeout(HEAD_TIMEOUT)
        head = b""
        while b"\r\n\r\n" not in head and len(head) < MAX_HEAD:
            chunk = self.request.recv(1024)
            if not chunk:
                break
            head += chunk
        return head

    def _reply(self, status: str) -> None:
        self.request.sendall(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())

    def handle(self) -> None:
        try:
            head = self._read_head()
        except OSError:
            return
        first = head.split(b"\r\n", 1)[0].decode("latin-1")
        target = parse_connect(first)
        host, port = target if target else ("", 0)
        allowed = target is not None and is_allowed(host, port, self.server.control_hosts)
        self.server.record(host, port, allowed)
        if not allowed:
            self._reply("403 Forbidden")
            return
        try:
            upstream = open_upstream(_normalize(host), port)
        except OSError:
            self._reply("502 Bad Gateway")
            return
        self.request.settimeout(None)
        upstream.settimeout(None)
        self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        t = threading.Thread(target=_pipe, args=(upstream, self.request), daemon=True)
        t.start()
        _pipe(self.request, upstream)
        t.join()
        upstream.close()


class _ProxyServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, control_hosts: list[str], log_path: Path) -> None:
        super().__init__(addr, _Handler)
        self.control_hosts = list(control_hosts)
        self.log_path = Path(log_path)
        self._lock = threading.Lock()

    def record(self, host: str, port: int, allowed: bool) -> None:
        line = json.dumps({"ts": time.time(), "host": host, "port": port, "allowed": allowed})
        with self._lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())


def make_server(host: str, port: int, control_hosts: list[str], log_path: Path) -> _ProxyServer:
    return _ProxyServer((host, port), control_hosts, log_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sensors.proxy.llm_proxy")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=3128)
    parser.add_argument("--scope", type=Path, default=Path("scope.yaml"))
    args = parser.parse_args(argv)
    log_dir = os.environ.get("LOG_DIR")
    if not log_dir:
        print("llm_proxy: LOG_DIR is not set", file=sys.stderr)
        return 2
    scope = ApprovedScope.load(args.scope)
    server = make_server(args.host, args.port, scope.control_hosts, Path(log_dir) / "llm_proxy.jsonl")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
