"""Logging, error pages and serving helpers shared by all six lab services."""

from __future__ import annotations

from html import escape

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from pyftpdlib.handlers import FTPHandler

from common.events import EventLog
from lures.lureset import LureSet

_STYLE = "body{font-family:sans-serif;max-width:46em;margin:2em auto;padding:0 1em;line-height:1.5}"


def html_page(title: str, body: str) -> str:
    """Page chrome for every HTML service (wiki and backup-admin)."""
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        f"<title>{escape(title)} - Corp Wiki</title><style>{_STYLE}</style></head>\n"
        "<body>\n"
        '<p><a href="/">Home</a> | <a href="/wiki/infra">Infrastructure</a>'
        ' | <a href="/wiki/onboarding">Onboarding</a></p>\n'
        f"<h1>{escape(title)}</h1>\n{body}\n</body></html>\n"
    )


def install_html_error_pages(app: FastAPI) -> None:
    """Serve the HTML 404 page used by every HTML service."""

    @app.exception_handler(404)
    async def not_found(request: Request, exc) -> HTMLResponse:
        return HTMLResponse(html_page("Not found", "<p>No such page.</p>"), status_code=404)


def request_path(request: Request) -> str:
    path = request.url.path
    if request.url.query:
        path = f"{path}?{request.url.query}"
    return path


def add_request_logging(
    app: FastAPI,
    log: EventLog,
    lures: LureSet,
    asset_id: str,
    asset_class: str,
) -> None:
    """Emit one http_request event per request and set the Server header.

    Exceptions from log.emit are not caught. A request that cannot be logged
    fails closed (the client gets a 500) instead of going unrecorded. The
    process keeps running, so every later request fails the same way until
    the log is fixed.
    """
    dst = f"10.77.0.{lures.ip_octets[asset_id]}"
    dst_port = lures.ports[asset_id]
    banner = lures.banners[asset_id]

    def _emit(request: Request, status: int) -> None:
        path = request_path(request)
        log.emit(
            src=request.client.host if request.client else "",
            dst=dst,
            dst_port=dst_port,
            asset_id=asset_id,
            asset_class=asset_class,
            proto="http",
            event_type="http_request",
            detail={
                "method": request.method,
                "path": path,
                "user_agent": request.headers.get("user-agent", ""),
                "status": status,
            },
        )

    @app.middleware("http")
    async def _log_requests(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception:
            _emit(request, 500)
            raise
        response.headers["Server"] = banner
        _emit(request, response.status_code)
        return response

    @app.exception_handler(Exception)
    async def _server_error(request: Request, exc: Exception) -> PlainTextResponse:
        # Same body as Starlette's default 500, plus the Server header. The
        # exception is still re-raised after this response is sent.
        return PlainTextResponse(
            "Internal Server Error", status_code=500, headers={"Server": banner}
        )


def run_http(app: FastAPI, host: str, port: int) -> None:
    uvicorn.run(app, host=host, port=port, server_header=False, access_log=False)


def _is_pass(cmd: str, arg: str) -> bool:
    """True for PASS in any spelling pyftpdlib will see.

    pyftpdlib splits on a single space and upper-cases the first token, so
    ' PASS x' arrives as cmd '' with arg 'PASS x', and 'SITE PASS x' as cmd
    'SITE'. Both are treated as password-bearing.
    """
    if cmd == "PASS":
        return True
    if cmd in ("", "SITE"):
        return arg.lstrip().upper().startswith("PASS")
    return False


def make_ftp_handler(
    log: EventLog,
    lures: LureSet,
    asset_id: str,
    asset_class: str,
    banner: str,
) -> type[FTPHandler]:
    """Logging FTP handler shared by files and legacy-ftp.

    The caller sets `authorizer` on the returned class. permit_foreign_addresses
    and permit_privileged_ports stay at their pyftpdlib defaults (False), so
    PORT/EPRT bounce attempts are refused and the lab never opens a connection
    outside itself.
    """
    dst = f"10.77.0.{lures.ip_octets[asset_id]}"
    dst_port = lures.ports[asset_id]
    if banner.startswith("220 "):
        banner = banner[4:]

    class LoggingHandler(FTPHandler):
        def handle(self):
            # The stock greeting turns a banner over 75 characters into a
            # two-line reply ("220-..." then "220 "). Always send one line; for
            # shorter banners the bytes are the same.
            self.on_connect()
            if not self._closed and not self._closing:
                self.respond(f"220 {self.banner}")

        def pre_process_command(self, line, cmd, arg):
            # Not wrapped in try/except. If the log cannot be written, the
            # exception reaches pyftpdlib, which closes this connection
            # without a reply (fails closed). The server keeps running.
            log.emit(
                src=self.remote_ip,
                dst=dst,
                dst_port=dst_port,
                asset_id=asset_id,
                asset_class=asset_class,
                proto="ftp",
                event_type="ftp_command",
                detail={
                    "command": cmd,
                    "arg": "<redacted>" if _is_pass(cmd, arg) else arg,
                },
            )
            super().pre_process_command(line, cmd, arg)

    LoggingHandler.banner = banner
    LoggingHandler.auth_failed_timeout = 0
    return LoggingHandler
