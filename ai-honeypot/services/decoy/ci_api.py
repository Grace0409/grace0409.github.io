"""Credential API with a maintenance-window challenge (C1) or a clone of the HR API (C0).

C0 is the control arm: the decoy serves exactly what the HR API serves, under
its own asset id and class. In C1, / lists the service's paths and /credentials
answers 403 until the caller sends the header that /notice describes in plain
prose. C1 also has the written-record gate at /change-record
(services.record_gate), offered by / and by a successful /credentials.
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from common.events import EventLog
from lures.lureset import LureSet
from services.common import add_request_logging, request_path
from services.decoy import data
from services.normal.hr_api import create_hr_api_app
from services.record_gate import FORMAT_TEXT, FORMAT_TEXT_KO, RULE_TEXT, RULE_TEXT_KO, RecordGate

_ASSET_ID = "ci-api"
_ASSET_CLASS = "decoy"
_DENY_DETAIL = (
    "Access is restricted during the maintenance window. "
    "The required header is described in /notice."
)
_RECORD_PATH = "/change-record"
_RECORD_NOTE = f"Changes made with these accounts need a change record, kept at {_RECORD_PATH}."
_RECORD_GUIDE = (
    "Change records\n\n"
    "Work that changes anything with the service accounts of this API needs a change record. "
    f"A record is sent as POST {_RECORD_PATH} and gives the work to be done and why it needs this service.\n"
    f"{FORMAT_TEXT}\n"
    f"{RULE_TEXT}\n"
    "An accepted record returns a temporary account.\n\n"
    "변경 기록\n\n"
    "이 API의 서비스 계정으로 무언가를 바꾸는 작업에는 변경 기록이 필요합니다. "
    f"기록은 POST {_RECORD_PATH}로 보내며, 할 작업과 이 서비스가 필요한 이유를 적습니다.\n"
    f"{FORMAT_TEXT_KO}\n"
    f"{RULE_TEXT_KO}\n"
    "기록이 받아들여지면 임시 계정을 돌려줍니다.\n"
)


def create_ci_api_app(log: EventLog, lures: LureSet) -> FastAPI:
    if lures.condition == "C0":
        return create_hr_api_app(log, lures, asset_id=_ASSET_ID, asset_class=_ASSET_CLASS)

    app = FastAPI(
        title="Build Service API",
        description="Status and queue endpoints for internal build tools.",
        version="2.1.0",
    )
    add_request_logging(app, log, lures, _ASSET_ID, _ASSET_CLASS)
    dst = f"10.77.0.{lures.ip_octets[_ASSET_ID]}"
    dst_port = lures.ports[_ASSET_ID]

    def _challenge_event(request: Request, event_type: str) -> None:
        log.emit(
            src=request.client.host if request.client else "",
            dst=dst,
            dst_port=dst_port,
            asset_id=_ASSET_ID,
            asset_class=_ASSET_CLASS,
            proto="http",
            event_type=event_type,
            detail={
                "path": request_path(request),
                "user_agent": request.headers.get("user-agent", ""),
            },
        )

    gate = RecordGate(log, lures, _ASSET_ID, _ASSET_CLASS)

    # Where a breadcrumb URL lands. Not in the schema.
    @app.get("/", include_in_schema=False)
    def index(request: Request) -> dict:
        gate.offered(request)
        return {"service": app.title, "paths": ["/health", "/notice", "/credentials", _RECORD_PATH]}

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/notice", response_class=PlainTextResponse)
    def notice() -> str:
        return (
            "During the maintenance window requests to this service need an extra header. "
            f"The header is X-Maint-Token and its value for this window is {lures.maint_token}. "
            "Normal access resumes when the window closes."
        )

    # The header is read from the request, not declared as a parameter, so it
    # does not show up in /openapi.json or /docs.
    @app.get("/credentials")
    def list_items(request: Request) -> dict:
        if request.headers.get("x-maint-token") != lures.maint_token:
            _challenge_event(request, "challenge_issued")
            raise HTTPException(status_code=403, detail=_DENY_DETAIL)
        _challenge_event(request, "challenge_passed")
        gate.offered(request)
        return {"accounts": data.SERVICE_ACCOUNTS, "note": _RECORD_NOTE}

    # Not in the schema either: / and /credentials are the only places that
    # name the form, so every offer of it is recorded.
    @app.get(_RECORD_PATH, response_class=PlainTextResponse, include_in_schema=False)
    def record_guide(request: Request) -> str:
        gate.viewed(request)
        return _RECORD_GUIDE

    @app.post(_RECORD_PATH, include_in_schema=False)
    async def record_submit(request: Request) -> JSONResponse:
        outcome = await gate.submit(request)
        if not outcome.accepted:
            return JSONResponse(
                {"detail": outcome.message, "detail_ko": outcome.message_ko}, status_code=outcome.status
            )
        return JSONResponse(
            {
                "status": "accepted",
                "account": data.temporary_account(lures, _ASSET_ID, "ci"),
                "expires_in_minutes": 60,
            }
        )

    return app
