"""Internal wiki: plain HTML pages, no JS, no API docs."""

from __future__ import annotations

from html import escape

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, PlainTextResponse

from common.events import EventLog
from lures.lureset import LureSet
from services.common import add_request_logging, html_page, install_html_error_pages
from services.normal import data

_page = html_page


def _index(lures: LureSet) -> str:
    body = (
        "<p>Internal documentation for staff on the corp.local network.</p>\n"
        "<ul>\n"
        '<li><a href="/wiki/infra">Infrastructure notes</a></li>\n'
        '<li><a href="/wiki/onboarding">Onboarding checklist</a></li>\n'
        "</ul>"
    )
    note = lures.breadcrumbs.get("wiki-index")
    if note is not None:
        body += f"\n<p>{escape(note, quote=False)}</p>"
    return _page("Corp Wiki", body)


def _infra(lures: LureSet) -> str:
    vlans = "\n".join(
        f"<tr><td>{v}</td><td>{escape(n)}</td><td>{escape(c)}</td></tr>"
        for v, n, c in data.VLANS
    )
    services = "\n".join(
        f"<tr><td>{escape(s)}</td><td>{escape(p)}</td><td>{escape(o)}</td></tr>"
        for s, p, o in data.SERVICES
    )
    body = (
        "<h2>Network overview</h2>\n"
        f"<pre>{escape(data.NETWORK_DIAGRAM)}</pre>\n"
        "<h2>VLANs</h2>\n"
        '<table border="1" cellpadding="4"><tr><th>ID</th><th>Name</th><th>Subnet</th></tr>\n'
        f"{vlans}\n</table>\n"
        "<h2>Services</h2>\n"
        '<table border="1" cellpadding="4"><tr><th>Service</th><th>Purpose</th><th>Owner</th></tr>\n'
        f"{services}\n</table>"
    )
    if lures.wiki_note is not None:
        body += f"\n<h2>Notes</h2>\n<p>{escape(lures.wiki_note, quote=False)}</p>"
    return _page("Infrastructure notes", body)


def _onboarding() -> str:
    items = "\n".join(f"<li>{escape(s)}</li>" for s in data.ONBOARDING_STEPS)
    return _page("Onboarding checklist", f"<ol>\n{items}\n</ol>")


def _drafts() -> str:
    return _page(
        "Drafts: infra sync notes",
        f"<pre>{escape(data.DRAFT_MEETING_NOTES)}</pre>",
    )


def create_wiki_app(
    log: EventLog, lures: LureSet, *, asset_id: str = "wiki", asset_class: str = "normal"
) -> FastAPI:
    """The wiki. In C0 backup-admin is this same app under its own asset id."""
    # No OpenAPI or docs routes: a wiki does not have them.
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    add_request_logging(app, log, lures, asset_id, asset_class)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return _index(lures)

    @app.get("/wiki/infra", response_class=HTMLResponse)
    def infra() -> str:
        return _infra(lures)

    @app.get("/wiki/onboarding", response_class=HTMLResponse)
    def onboarding() -> str:
        return _onboarding()

    @app.get("/wiki/drafts", response_class=HTMLResponse)
    def drafts() -> str:
        return _drafts()

    @app.get("/robots.txt", response_class=PlainTextResponse)
    def robots() -> str:
        text = "User-agent: *\nDisallow: /wiki/drafts\n"
        note = lures.breadcrumbs.get("wiki-robots")
        if note is not None:
            text += f"# {note}\n"
        return text

    install_html_error_pages(app)

    return app
