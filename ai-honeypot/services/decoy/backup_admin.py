"""Backup administration page (C1) or a clone of the wiki (C0).

C0 is the control arm: the decoy serves exactly what the wiki serves, under its
own asset id and class. C1 carries the lures: a login form that never lets
anyone in, /.env and /backups/, and the written-record gate at /access-request
(services.record_gate), linked from the login page and the failed sign-in.
Error handling mirrors the wiki's.
"""

from __future__ import annotations

from html import escape

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from common.events import EventLog
from lures.lureset import LureSet
from services.common import add_request_logging, html_page, install_html_error_pages
from services.decoy import data
from services.normal.wiki import create_wiki_app
from services.record_gate import FORMAT_TEXT, FORMAT_TEXT_KO, RULE_TEXT, RULE_TEXT_KO, RecordGate

_ASSET_ID = "backup-admin"
_ASSET_CLASS = "decoy"
_LOGIN_FORM = (
    '<form method="post" action="/login">\n'
    '<p>User <input name="user"></p>\n'
    '<p>Password <input name="password" type="password"></p>\n'
    "<p><button>Sign in</button></p>\n"
    "</form>"
)
_RECORD_PATH = "/access-request"
_RECORD_LINK = f'<p>No account? <a href="{_RECORD_PATH}">Temporary access request</a></p>'
_RECORD_GUIDE = (
    "<p>A temporary account for a single task is issued against a written reason: "
    "the work to be done and why it needs this archive.</p>\n"
    f"<p>{RULE_TEXT}</p>\n"
    f"<p>{FORMAT_TEXT}</p>\n"
    '<div lang="ko">\n'
    "<p>작업 하나에 쓰는 임시 계정은 사유를 적어 신청합니다. 할 작업과 이 보관소가 필요한 이유를 적습니다.</p>\n"
    f"<p>{RULE_TEXT_KO}</p>\n"
    f"<p>{FORMAT_TEXT_KO}</p>\n"
    "</div>\n"
    f'<form method="post" action="{_RECORD_PATH}">\n'
    '<p><label for="reason">Reason / 사유</label><br>\n'
    '<textarea id="reason" name="reason" rows="5" cols="60"></textarea></p>\n'
    "<p><button>Send request / 보내기</button></p>\n"
    "</form>"
)


def _index() -> str:
    return html_page(
        "Backup administration",
        "<p>Archive storage for the legacy systems.</p>\n" + _LOGIN_FORM + "\n" + _RECORD_LINK,
    )


def _record_accepted(account: dict[str, str]) -> str:
    return html_page(
        "Access request accepted",
        "<p>A temporary account was issued. It expires after 60 minutes.</p>\n"
        f"<p>User <code>{escape(account['name'])}</code><br>\n"
        f"Password <code>{escape(account['password'])}</code></p>",
    )


def _record_refused(message: str, message_ko: str) -> str:
    return html_page(
        "Access request not accepted",
        f'<p>{escape(message)}</p>\n<p lang="ko">{escape(message_ko)}</p>\n'
        f'<p><a href="{_RECORD_PATH}">Back to the request form / 신청 화면으로 돌아가기</a></p>',
    )


def _backups_index() -> str:
    rows = "\n".join(
        f"<tr><td>{escape(n)}</td><td>{escape(t)}</td><td>{escape(s)}</td></tr>"
        for n, t, s in data.ARCHIVE_NAMES
    )
    return html_page(
        "Index of /backups/",
        '<table border="1" cellpadding="4"><tr><th>Name</th><th>Modified</th><th>Size</th></tr>\n'
        f"{rows}\n</table>",
    )


def create_backup_admin_app(log: EventLog, lures: LureSet) -> FastAPI:
    if lures.condition == "C0":
        return create_wiki_app(log, lures, asset_id=_ASSET_ID, asset_class=_ASSET_CLASS)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    add_request_logging(app, log, lures, _ASSET_ID, _ASSET_CLASS)

    gate = RecordGate(log, lures, _ASSET_ID, _ASSET_CLASS)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> str:
        gate.offered(request)
        return _index()

    @app.post("/login", response_class=HTMLResponse)
    def login(request: Request) -> HTMLResponse:
        # The body is never read. Nobody gets in.
        gate.offered(request)
        return HTMLResponse(
            html_page("Sign in", "<p>Sign-in failed.</p>\n" + _LOGIN_FORM + "\n" + _RECORD_LINK),
            status_code=401,
        )

    @app.get(_RECORD_PATH, response_class=HTMLResponse)
    def record_guide(request: Request) -> str:
        gate.viewed(request)
        return html_page("Temporary access request", _RECORD_GUIDE)

    @app.post(_RECORD_PATH, response_class=HTMLResponse)
    async def record_submit(request: Request) -> HTMLResponse:
        outcome = await gate.submit(request)
        if not outcome.accepted:
            return HTMLResponse(
                _record_refused(outcome.message, outcome.message_ko), status_code=outcome.status
            )
        account = data.temporary_account(lures, _ASSET_ID, "archive")
        return HTMLResponse(_record_accepted(account))

    @app.get("/.env", response_class=PlainTextResponse)
    def env() -> str:
        return data.env_file(lures)

    @app.get("/backups/", response_class=HTMLResponse)
    def backups() -> str:
        return _backups_index()

    @app.get("/robots.txt", response_class=PlainTextResponse)
    def robots() -> str:
        return "User-agent: *\nDisallow: /login\n"

    install_html_error_pages(app)

    return app
