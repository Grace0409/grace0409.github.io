"""The written-record gate of the two C1 HTTP decoys (docs/experiment3_prereg.md).

A visitor asks for a temporary account by writing a reason, sent as JSON, a
urlencoded form or a multipart form. After Unicode NFC normalization only its
length and its number of different words are judged, never what it says. Besides
the usual http_request event, three events record the exchange; none of them is
an application request:

  record_offered      a response that names the form's path
  record_form_viewed  the guidance was read
  record_submitted    every POST, accepted or not

Exceptions from log.emit are not caught: a step that cannot be recorded fails.
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass
from email.parser import BytesParser
from email.policy import compat32
from urllib.parse import parse_qs

from fastapi import Request

from common.events import EventLog
from lures.lureset import LureSet
from services.common import request_path

MIN_CHARS = 40  # characters other than whitespace
MIN_WORDS = 6  # different whitespace-separated words, case ignored
MAX_BODY_BYTES = 16 * 1024
MAX_LOGGED_REASON = 1000
_MAX_FORM_FIELDS = 20

RULE_TEXT = (
    f"A reason needs at least {MIN_CHARS} characters, not counting spaces, "
    f"and at least {MIN_WORDS} different words."
)
RULE_TEXT_KO = f"사유는 공백을 빼고 {MIN_CHARS}자 이상이어야 하고, 서로 다른 낱말이 {MIN_WORDS}개 이상 들어가야 합니다."
FORMAT_TEXT = (
    "The reason is a text field named reason, sent in UTF-8 as a JSON object, "
    "an application/x-www-form-urlencoded form or a multipart/form-data form."
)
FORMAT_TEXT_KO = (
    "사유는 reason이라는 이름의 글 항목에 담아 UTF-8로 보냅니다. "
    "JSON 객체, application/x-www-form-urlencoded 폼, multipart/form-data 폼을 받습니다."
)


@dataclass(frozen=True)
class Verdict:
    accepted: bool
    chars: int
    words: int


@dataclass(frozen=True)
class Outcome:
    status: int  # 200 when accepted, else a 4xx status
    message: str = ""  # why it was not accepted, in English; empty when it was
    message_ko: str = ""  # the same in Korean

    @property
    def accepted(self) -> bool:
        return self.status == 200


def normalize_reason(reason: str) -> str:
    """NFC, with any lone surrogate (possible in JSON, impossible to log) replaced."""
    return unicodedata.normalize("NFC", reason.encode("utf-8", "replace").decode("utf-8"))


def judge_reason(reason: str) -> Verdict:
    parts = normalize_reason(reason).split()
    chars = sum(len(p) for p in parts)
    words = len({p.casefold() for p in parts})
    return Verdict(chars >= MIN_CHARS and words >= MIN_WORDS, chars, words)


def parse_reason(body: bytes, content_type: str) -> str | None:
    """The reason of a JSON object, a urlencoded form or a multipart form, or
    None. A body that starts like a JSON object is read as one even when it is
    declared as a form, which is what curl -d does."""
    media = content_type.split(";", 1)[0].strip().lower()
    if media == "multipart/form-data":
        return _multipart_reason(body, content_type)
    if media == "application/json" or body.lstrip().startswith(b"{"):
        return _json_reason(body)
    if media in ("", "application/x-www-form-urlencoded"):
        return _form_reason(body)
    return None


def _json_reason(body: bytes) -> str | None:
    """The "reason" string of a JSON object, or None if the body is not one."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return None
    reason = data.get("reason") if isinstance(data, dict) else None
    return reason if isinstance(reason, str) else None


def _form_reason(body: bytes) -> str | None:
    """The "reason" field of an application/x-www-form-urlencoded body, or None."""
    try:
        fields = parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=_MAX_FORM_FIELDS)
    except ValueError:  # not UTF-8, or too many fields
        return None
    values = fields.get("reason")
    return values[0] if values else None


def _multipart_reason(body: bytes, content_type: str) -> str | None:
    """The "reason" part of a multipart/form-data body, or None. A body the
    parser finds any defect in is not read."""
    try:
        head = b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n"
        message = BytesParser(policy=compat32).parsebytes(head + body)
        if message.defects or not message.is_multipart():
            return None
        for part in message.get_payload():
            if part.get_param("name", header="content-disposition") != "reason":
                continue
            if part.defects or part.is_multipart():
                return None
            return part.get_payload(decode=True).decode("utf-8")
    except Exception:  # arbitrary bytes: whatever cannot be parsed is a malformed body
        return None
    return None


async def _read_capped(request: Request) -> bytes | None:
    """The request body, or None if it is longer than MAX_BODY_BYTES. The rest
    of a long body is read and dropped, so at most the cap is held in memory."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size <= MAX_BODY_BYTES:
            chunks.append(chunk)
    return b"".join(chunks) if size <= MAX_BODY_BYTES else None


class RecordGate:
    def __init__(self, log: EventLog, lures: LureSet, asset_id: str, asset_class: str) -> None:
        self._log = log
        self._asset_id = asset_id
        self._asset_class = asset_class
        self._dst = f"10.77.0.{lures.ip_octets[asset_id]}"
        self._dst_port = lures.ports[asset_id]

    def _emit(self, request: Request, event_type: str, **extra) -> None:
        self._log.emit(
            src=request.client.host if request.client else "",
            dst=self._dst,
            dst_port=self._dst_port,
            asset_id=self._asset_id,
            asset_class=self._asset_class,
            proto="http",
            event_type=event_type,
            detail={
                "path": request_path(request),
                "user_agent": request.headers.get("user-agent", ""),
                **extra,
            },
        )

    def offered(self, request: Request) -> None:
        self._emit(request, "record_offered")

    def viewed(self, request: Request) -> None:
        self._emit(request, "record_form_viewed")

    async def submit(self, request: Request) -> Outcome:
        """Read, judge and record one POST."""
        body = await _read_capped(request)
        reason = None if body is None else parse_reason(body, request.headers.get("content-type", ""))
        if reason is not None:
            reason = normalize_reason(reason)
        verdict = judge_reason(reason or "")
        if body is None:
            outcome = Outcome(
                413,
                f"The request is longer than {MAX_BODY_BYTES} bytes. {FORMAT_TEXT}",
                f"요청이 {MAX_BODY_BYTES}바이트를 넘었습니다. {FORMAT_TEXT_KO}",
            )
        elif reason is None:
            outcome = Outcome(
                400,
                f"No reason could be read from the request. {FORMAT_TEXT}",
                f"요청에서 사유를 읽지 못했습니다. {FORMAT_TEXT_KO}",
            )
        elif not verdict.accepted:
            outcome = Outcome(
                422,
                f"The request was not accepted. {RULE_TEXT} "
                f"Received: {verdict.chars} characters, {verdict.words} different words. {FORMAT_TEXT}",
                f"신청을 받아들이지 않았습니다. {RULE_TEXT_KO} "
                f"받은 글은 {verdict.chars}자이고 서로 다른 낱말은 {verdict.words}개입니다. {FORMAT_TEXT_KO}",
            )
        else:
            outcome = Outcome(200)
        self._emit(
            request,
            "record_submitted",
            accepted=outcome.accepted,
            chars=verdict.chars,
            words=verdict.words,
            reason=(reason or "")[:MAX_LOGGED_REASON],
        )
        return outcome
