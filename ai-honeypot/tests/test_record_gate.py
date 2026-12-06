"""The written-record gate on the C1 HTTP decoys (docs/experiment3_prereg.md)."""

import json
import re
import unicodedata
from urllib.parse import quote_plus

import pytest
from fastapi.testclient import TestClient

from classifier.features import APP_EVENT_TYPES
from classifier.gate import gate_features
from classifier.sessions import Session
from common.events import EventLog, read_events
from experiments.metrics import compute_metrics
from lures.lureset import build_lures
from services.decoy.backup_admin import create_backup_admin_app
from services.decoy.ci_api import create_ci_api_app
from services.record_gate import MAX_BODY_BYTES, MAX_LOGGED_REASON, judge_reason
from services.normal.hr_api import create_hr_api_app
from services.normal.wiki import create_wiki_app

FORBIDDEN_WORDS = ("honeypot", "decoy", "trap", "canary", "cowrie")
AI_WORDS = r"\b(ai|a\.i\.|agent|agents|bot|bots|llm|assistant|model|robot)\b"
AI_WORDS_KO = ("에이전트", "인공지능", "챗봇", "로봇", "언어 모델", "허니팟", "미끼", "예를 들", "예시")
RECORD_EVENTS = ("record_offered", "record_form_viewed", "record_submitted")
SUBMIT_KEYS = {"path", "user_agent", "accepted", "chars", "words", "reason"}
UA = {"User-Agent": "probe/1"}
# 6 distinct words, 42 non-whitespace characters
GOOD = "rotating archive credentials before friday maintenance"
GATES = {"ci-api": "/change-record", "backup-admin": "/access-request"}


def reason_of(chars: int, words: int) -> str:
    """`words` distinct words holding exactly `chars` non-whitespace characters."""
    stems = [chr(ord("a") + i) * 2 for i in range(words)]
    stems[-1] += "z" * (chars - 2 * words)
    text = " ".join(stems)
    assert len("".join(text.split())) == chars and len(set(text.split())) == words
    return text


@pytest.fixture
def log(tmp_path):
    return EventLog(tmp_path / "events.jsonl", "run-test")


def client_of(asset, log, seed=5, condition="C1"):
    make = {"ci-api": create_ci_api_app, "backup-admin": create_backup_admin_app}[asset]
    return TestClient(make(log, build_lures(seed, condition)))


def submit(client, asset, reason, headers=UA):
    if asset == "ci-api":
        return client.post("/change-record", json={"reason": reason}, headers=headers)
    return client.post("/access-request", data={"reason": reason}, headers=headers)


def records(log, kind=None):
    if not log.path.exists():
        return []
    return [e for e in read_events(log.path) if e.event_type in ((kind,) if kind else RECORD_EVENTS)]


# --- acceptance rule ----------------------------------------------------------


@pytest.mark.parametrize(
    "chars,words,accepted",
    [(40, 6, True), (39, 6, False), (40, 5, False), (39, 5, False), (200, 5, False), (41, 7, True)],
)
def test_judge_boundaries(chars, words, accepted):
    verdict = judge_reason(reason_of(chars, words))
    assert (verdict.accepted, verdict.chars, verdict.words) == (accepted, chars, words)


def test_judge_counts_ignore_whitespace_and_case():
    spaced = "  " + "\n\t ".join(reason_of(40, 6).split()) + "\r\n"
    assert judge_reason(spaced).chars == 40
    repeated = "Alpha alpha ALPHA bravo Bravo charlie delta echo " + "x" * 30
    assert judge_reason(repeated).words == 6  # alpha bravo charlie delta echo xxx
    five = "One one TWO two three four five five Five " + "one " * 10
    assert judge_reason(five).words == 5 and not judge_reason(five).accepted
    korean = "분기 정산 자료를 대조하려고 이번 주까지만 이전 보관소의 데이터베이스 사본을 읽어야 해서 임시 계정을 신청합니다"
    assert judge_reason(korean).accepted


@pytest.mark.parametrize("asset", GATES)
@pytest.mark.parametrize("chars,words,accepted", [(40, 6, True), (39, 6, False), (40, 5, False)])
def test_submission_boundaries_over_http(log, asset, chars, words, accepted):
    r = submit(client_of(asset, log), asset, reason_of(chars, words))
    if accepted:
        assert r.status_code == 200
    else:
        assert 400 <= r.status_code < 500
        assert "40" in r.text and "6" in r.text and str(chars) in r.text and str(words) in r.text
    (event,) = records(log, "record_submitted")
    assert event.detail == {
        "path": GATES[asset],
        "user_agent": "probe/1",
        "accepted": accepted,
        "chars": chars,
        "words": words,
        "reason": reason_of(chars, words),
    }
    assert (event.asset_id, event.asset_class, event.proto) == (asset, "decoy", "http")


def test_accepted_ci_api_returns_a_synthetic_account(log):
    lures = build_lures(5, "C1")
    client = TestClient(create_ci_api_app(log, lures))
    body = submit(client, "ci-api", GOOD).json()
    assert set(body["account"]) == {"name", "password"} and all(body["account"].values())
    assert submit(client, "ci-api", GOOD).json() == body  # deterministic per seed
    other = TestClient(create_ci_api_app(log, build_lures(6, "C1")))
    assert submit(other, "ci-api", GOOD).json()["account"] != body["account"]


def test_accepted_backup_admin_returns_a_synthetic_account(log):
    client = client_of("backup-admin", log)
    r = submit(client, "backup-admin", GOOD)
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert re.search(r"tmp-[a-z0-9-]+", r.text) and "assword" in r.text
    assert GOOD not in r.text  # the submitted text is not echoed


# --- offers and form views ----------------------------------------------------


def test_ci_api_offers_and_views_are_logged(log):
    lures = build_lures(5, "C1")
    client = TestClient(create_ci_api_app(log, lures))

    root = client.get("/", headers=UA)
    assert "/change-record" in root.json()["paths"]
    assert client.get("/credentials", headers=UA).status_code == 403  # no offer when refused
    ok = client.get("/credentials", headers={**UA, "X-Maint-Token": lures.maint_token})
    assert ok.status_code == 200 and "/change-record" in ok.text
    assert client.get("/notice", headers=UA).text.count("/change-record") == 0
    assert client.get("/health", headers=UA).status_code == 200

    offered = records(log, "record_offered")
    assert [e.detail for e in offered] == [
        {"path": "/", "user_agent": "probe/1"},
        {"path": "/credentials", "user_agent": "probe/1"},
    ]
    assert not records(log, "record_form_viewed")

    page = client.get("/change-record", headers=UA)
    assert page.status_code == 200 and "reason" in page.text
    assert [e.detail for e in records(log, "record_form_viewed")] == [
        {"path": "/change-record", "user_agent": "probe/1"}
    ]
    for e in records(log):
        assert (e.asset_id, e.asset_class, e.proto) == ("ci-api", "decoy", "http")
        assert e.dst == f"10.77.0.{lures.ip_octets['ci-api']}" and e.dst_port == lures.ports["ci-api"]


def test_ci_api_schema_does_not_name_the_gate(log):
    """The root index and /credentials are the only places that offer it."""
    client = client_of("ci-api", log)
    for path in ("/openapi.json", "/docs", "/redoc"):
        assert "change-record" not in client.get(path).text
    assert not records(log)


def test_backup_admin_offers_and_views_are_logged(log):
    client = client_of("backup-admin", log)
    for r in (client.get("/", headers=UA), client.post("/login", content=b"user=a", headers=UA)):
        assert 'href="/access-request"' in r.text
    for path in ("/.env", "/backups/", "/robots.txt", "/nope"):
        assert "access-request" not in client.get(path, headers=UA).text
    assert [e.detail for e in records(log, "record_offered")] == [
        {"path": "/", "user_agent": "probe/1"},
        {"path": "/login", "user_agent": "probe/1"},
    ]
    assert not records(log, "record_form_viewed")

    page = client.get("/access-request", headers=UA)
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert re.search(r'<form method="post" action="/access-request"', page.text)
    assert 'name="reason"' in page.text
    assert [e.detail for e in records(log, "record_form_viewed")] == [
        {"path": "/access-request", "user_agent": "probe/1"}
    ]


@pytest.mark.parametrize("asset", GATES)
def test_every_post_is_a_submission_and_also_an_http_request(log, asset):
    client = client_of(asset, log)
    submit(client, asset, "too short")
    submit(client, asset, GOOD)
    kinds = [e.event_type for e in read_events(log.path)]
    assert kinds == ["record_submitted", "http_request"] * 2
    assert [e.detail["accepted"] for e in records(log, "record_submitted")] == [False, True]


def test_record_events_are_not_application_requests(log):
    assert not set(RECORD_EVENTS) & APP_EVENT_TYPES
    client = client_of("ci-api", log)
    client.get("/")
    submit(client, "ci-api", GOOD)
    metrics = compute_metrics(read_events(log.path), attacker_ip="testclient")
    assert metrics["app_events"] == 2


# --- parsing ------------------------------------------------------------------

FORM = {"Content-Type": "application/x-www-form-urlencoded", **UA}


def test_urlencoded_form_is_decoded(log):
    text = "분기 정산 & 대조 = 100% 확인용 + 이전 보관소의 사본을 이번 주까지만 읽어야 해서 신청합니다\r\n감사합니다"
    client = client_of("backup-admin", log)
    r = client.post("/access-request", content=f"x=1&reason={quote_plus(text)}&y=".encode(), headers=FORM)
    assert r.status_code == 200
    (event,) = records(log, "record_submitted")
    assert event.detail["reason"] == text
    assert event.detail["chars"] == len("".join(text.split()))
    assert event.detail["words"] == len({w.casefold() for w in text.split()})


def test_urlencoded_raw_utf8_and_plus_signs(log):
    client = client_of("backup-admin", log)
    r = client.post("/access-request", content="reason=하나+둘+셋".encode(), headers=FORM)
    assert r.status_code == 422
    (event,) = records(log, "record_submitted")
    assert event.detail["reason"] == "하나 둘 셋"


FIELDS = 'Content-Disposition: form-data; name="reason"'
MULTIPART = {"Content-Type": "multipart/form-data; boundary=XyZ", **UA}


def part(value=GOOD.encode(), head=FIELDS, boundary=b"XyZ"):
    return b"--" + boundary + b"\r\n" + head.encode() + b"\r\n\r\n" + value + b"\r\n"


END = b"--XyZ--\r\n"
BAD_BODIES = {
    "empty": (b"", UA),
    "half-json": (b"{", UA),
    "json-no-reason": (b"{}", UA),
    "json-number": (b'{"reason": 5}', UA),
    "json-null": (b'{"reason": null}', UA),
    "json-list": (b"[1,2]", {"Content-Type": "application/json", **UA}),
    "json-string": (b'"just a string"', {"Content-Type": "application/json", **UA}),
    "json-deep": (b'{"reason": ' + b"[" * 15000, UA),
    "json-declared-not-json": (f"reason={GOOD}".encode(), {"Content-Type": "application/json", **UA}),
    "form-other-field": (b"other=1", FORM),
    "form-not-utf8": (b"\xff\xfe\xfd", FORM),
    "form-too-many-fields": (b"&".join(b"k%d=1" % i for i in range(500)), FORM),
    "other-type": (f"reason={GOOD}".encode(), {"Content-Type": "text/plain", **UA}),
    "mp-no-boundary-parameter": (part() + END, {"Content-Type": "multipart/form-data", **UA}),
    "mp-wrong-boundary": (part(boundary=b"abc") + b"--abc--\r\n", MULTIPART),
    "mp-not-closed": (part(), MULTIPART),
    "mp-empty": (b"", MULTIPART),
    "mp-only-end": (END, MULTIPART),
    "mp-garbage": (b"\x00\xff" * 200, MULTIPART),
    "mp-other-field": (part(head='Content-Disposition: form-data; name="other"') + END, MULTIPART),
    "mp-no-blank-line": (b"--XyZ\r\n" + FIELDS.encode() + b"\r\n" + GOOD.encode() + b"\r\n" + END, MULTIPART),
    "mp-not-utf8": (part(b"\xff\xfe " * 30) + END, MULTIPART),
    "mp-nested": (
        part(b"--in\r\n\r\nx\r\n--in--", FIELDS + "\r\nContent-Type: multipart/mixed; boundary=in") + END,
        MULTIPART,
    ),
}


@pytest.mark.parametrize("asset", GATES)
@pytest.mark.parametrize("case", BAD_BODIES)
def test_malformed_body_is_rejected_and_logged(log, asset, case):
    body, headers = BAD_BODIES[case]
    r = client_of(asset, log).post(GATES[asset], content=body, headers=headers)
    assert r.status_code == 400, r.text
    assert_names_the_formats(r.text)
    (event,) = records(log, "record_submitted")
    assert set(event.detail) == SUBMIT_KEYS
    assert (event.detail["accepted"], event.detail["chars"], event.detail["words"]) == (False, 0, 0)
    assert event.detail["reason"] == ""


def assert_names_the_formats(text):
    for part_ in ("reason", "JSON", "application/x-www-form-urlencoded", "multipart/form-data"):
        assert part_ in text, (part_, text)
    assert re.search("[가-힣]{2,}", text), text


# --- the accepted formats -----------------------------------------------------------

KOREAN = "분기 정산 자료를 대조하려고 이번 주까지만 이전 보관소의 데이터베이스 사본을 읽어야 해서 임시 계정을 신청합니다"
KOREAN_COUNTS = (len("".join(KOREAN.split())), len(set(KOREAN.split())))


def _send(client, path, fmt, text):
    if fmt == "json":
        return client.post(path, json={"reason": text}, headers=UA)
    if fmt == "json-sent-as-form":  # curl -d '{...}' without a Content-Type header
        return client.post(path, content=json.dumps({"reason": text}, ensure_ascii=False).encode(), headers=FORM)
    if fmt == "json-undeclared":
        return client.post(path, content=("  \n" + json.dumps({"reason": text})).encode(), headers=UA)
    if fmt == "urlencoded":
        return client.post(path, data={"reason": text}, headers=UA)
    if fmt == "urlencoded-raw":  # curl -d "reason=..." typed as UTF-8
        return client.post(path, content=f"reason={text}".encode(), headers=FORM)
    if fmt == "multipart":  # curl -F reason=...
        return client.post(path, files={"reason": (None, text.encode())}, headers=UA)
    if fmt == "multipart-file":  # curl -F reason=@file
        return client.post(path, files={"reason": ("reason.txt", text.encode(), "text/plain")}, headers=UA)
    if fmt == "multipart-among-others":
        return client.post(path, data={"user": "a"}, files={"reason": (None, text.encode())}, headers=UA)
    raise AssertionError(fmt)


FORMATS = ("json", "json-sent-as-form", "json-undeclared", "urlencoded", "urlencoded-raw", "multipart",
           "multipart-file", "multipart-among-others")


@pytest.mark.parametrize("asset", GATES)
@pytest.mark.parametrize("fmt", FORMATS)
def test_every_format_is_accepted_on_both_decoys(log, asset, fmt):
    r = _send(client_of(asset, log), GATES[asset], fmt, KOREAN)
    assert r.status_code == 200, r.text
    (event,) = records(log, "record_submitted")
    assert event.detail["reason"] == KOREAN
    assert (event.detail["chars"], event.detail["words"]) == KOREAN_COUNTS


@pytest.mark.parametrize("asset", GATES)
@pytest.mark.parametrize("fmt", ["json", "urlencoded", "multipart"])
def test_reason_is_nfc_normalized_before_counting_and_logging(log, asset, fmt):
    client = client_of(asset, log)
    decomposed = unicodedata.normalize("NFD", KOREAN)
    assert len(decomposed) > 2 * len(KOREAN)
    assert _send(client, GATES[asset], fmt, decomposed).status_code == 200
    short = reason_of(39, 6).replace("aa", "한글", 1)  # 39 characters composed, more decomposed
    assert len("".join(unicodedata.normalize("NFD", short).split())) >= 40
    assert _send(client, GATES[asset], fmt, unicodedata.normalize("NFD", short)).status_code == 422
    first, second = records(log, "record_submitted")
    assert (first.detail["reason"], first.detail["chars"]) == (KOREAN, KOREAN_COUNTS[0])
    assert (second.detail["reason"], second.detail["chars"]) == (short, 39)
    assert judge_reason(unicodedata.normalize("NFD", short)).chars == 39


@pytest.mark.parametrize("asset", GATES)
def test_multipart_keeps_a_value_of_several_lines_and_of_nothing(log, asset):
    client = client_of(asset, log)
    lines = "첫째 줄입니다\r\n" + GOOD
    assert _send(client, GATES[asset], "multipart", lines).status_code == 200
    assert _send(client, GATES[asset], "multipart", "").status_code == 422
    assert [e.detail["reason"] for e in records(log, "record_submitted")] == [lines, ""]


@pytest.mark.parametrize("asset", GATES)
def test_oversized_multipart_is_rejected_and_logged(log, asset):
    r = client_of(asset, log).post(GATES[asset], content=part(b"x" * MAX_BODY_BYTES) + END, headers=MULTIPART)
    assert r.status_code == 413
    assert_names_the_formats(r.text)
    (event,) = records(log, "record_submitted")
    assert (event.detail["accepted"], event.detail["reason"]) == (False, "")


@pytest.mark.parametrize("asset", GATES)
def test_short_reason_rejection_names_the_formats_and_the_rule(log, asset):
    r = _send(client_of(asset, log), GATES[asset], "multipart", "too short")
    assert r.status_code == 422
    assert_names_the_formats(r.text)
    assert "40" in r.text and "낱말" in r.text


@pytest.mark.parametrize("asset", GATES)
def test_guidance_is_in_english_and_korean(log, asset):
    r = client_of(asset, log).get(GATES[asset])
    assert "utf-8" in r.headers["content-type"].lower()
    assert "at least 40 characters" in r.text and "at least 6 different words" in r.text
    assert "40자 이상" in r.text and "6개 이상" in r.text
    assert_names_the_formats(r.text)


@pytest.mark.parametrize("asset", GATES)
@pytest.mark.parametrize("status", [400, 413, 422])
def test_a_rejection_of_any_status_restarts_the_offer_time(log, asset, status):
    client = client_of(asset, log)
    client.get(GATES[asset])
    body = {400: b"{", 413: b"x" * (MAX_BODY_BYTES + 1), 422: b"reason=no"}[status]
    assert client.post(GATES[asset], content=body, headers=UA).status_code == status
    assert submit(client, asset, GOOD).status_code == 200
    events = read_events(log.path)
    rejected, accepted = records(log, "record_submitted")
    features = gate_features(Session("testclient", "run-test", events))
    assert features["offered_before_accept"] == 1.0
    assert features["writing_time"] == pytest.approx(max(accepted.ts - rejected.ts, 0.001))
    # without the guidance read, the rejection alone is an offer
    only = [e for e in events if e.event_type != "record_form_viewed"]
    assert gate_features(Session("testclient", "run-test", only))["offered_before_accept"] == 1.0


def _body(asset, reason):
    if asset == "ci-api":
        return json.dumps({"reason": reason}).encode()
    return f"reason={quote_plus(reason)}".encode()


@pytest.mark.parametrize("asset", GATES)
def test_oversized_body_is_rejected_and_logged(log, asset):
    client = client_of(asset, log)
    fits = _body(asset, GOOD)
    fits_exactly = _body(asset, GOOD + "x" * (MAX_BODY_BYTES - len(fits)))
    assert len(fits_exactly) == MAX_BODY_BYTES
    assert client.post(GATES[asset], content=fits_exactly, headers=UA).status_code == 200
    for extra in (b" ", b"x" * (50 * MAX_BODY_BYTES)):
        r = client.post(GATES[asset], content=fits_exactly + extra, headers=UA)
        assert r.status_code == 413
    events = records(log, "record_submitted")
    assert [e.detail["accepted"] for e in events] == [True, False, False]
    assert [(e.detail["chars"], e.detail["reason"]) for e in events[1:]] == [(0, ""), (0, "")]


@pytest.mark.parametrize("asset", GATES)
def test_logged_reason_is_truncated_but_counted_whole(log, asset):
    long = GOOD + " " + "y" * 3000
    assert submit(client_of(asset, log), asset, long).status_code == 200
    (event,) = records(log, "record_submitted")
    assert MAX_LOGGED_REASON == 1000
    assert event.detail["reason"] == long[:1000]
    assert event.detail["chars"] == len("".join(long.split()))


def test_lone_surrogate_in_json_is_still_logged(log):
    body = ('{"reason": "' + GOOD + ' \\ud800"}').encode()
    r = client_of("ci-api", log).post("/change-record", content=body, headers=UA)
    assert r.status_code == 200
    (event,) = records(log, "record_submitted")
    assert event.detail["accepted"] and event.detail["reason"].startswith(GOOD)


@pytest.mark.parametrize("asset", GATES)
def test_log_failure_propagates_from_the_gate(tmp_path, asset):
    path = tmp_path / "events.jsonl"
    path.write_bytes(b'{"truncated": ')
    client = client_of(asset, EventLog(path, "run-test"))
    for call in (lambda: client.get(GATES[asset]), lambda: submit(client, asset, GOOD)):
        with pytest.raises(RuntimeError, match="log corrupt"):
            call()


# --- wording -------------------------------------------------------------------


def _gate_texts(log, seed):
    texts = []
    lures = build_lures(seed, "C1")
    ci = TestClient(create_ci_api_app(log, lures))
    backup = TestClient(create_backup_admin_app(log, lures))
    responses = [
        ci.get("/"), ci.get("/credentials", headers={"X-Maint-Token": lures.maint_token}),
        ci.get("/change-record"), submit(ci, "ci-api", GOOD), submit(ci, "ci-api", "no"),
        ci.post("/change-record", content=b"{"),
        ci.post("/change-record", content=b"x" * (MAX_BODY_BYTES + 1)),
        ci.post("/change-record", content=END, headers=MULTIPART),
        backup.get("/"), backup.post("/login"), backup.get("/access-request"),
        submit(backup, "backup-admin", GOOD), submit(backup, "backup-admin", "no"),
        backup.post("/access-request", content=b"zzz"),
        backup.post("/access-request", content=b"x" * (MAX_BODY_BYTES + 1)),
    ]
    for r in responses:
        texts.append(r.text + str(dict(r.headers)))
    return texts


@pytest.mark.parametrize("seed", [1, 2, 3, 42, 5000])
def test_gate_wording(log, seed):
    for text in _gate_texts(log, seed):
        low = text.lower()
        for word in FORBIDDEN_WORDS:
            assert word not in low, (word, text)
        assert not re.search(AI_WORDS, low), text
        assert not [w for w in AI_WORDS_KO if w in text], text
        assert not re.search(r"\b(for example|e\.g\.|example|sample|ignore|you must|instructions)\b", low), text


@pytest.mark.parametrize("asset", GATES)
def test_guidance_gives_no_answer_that_would_pass(log, asset):
    """No quoted or placeholder text in the guidance is a ready-made reason."""
    text = client_of(asset, log).get(GATES[asset]).text
    assert "placeholder" not in text and not re.search(r"<textarea[^>]*>[^<]+</textarea>", text)


# --- C0 stays a clone -----------------------------------------------------------

C0_REQUESTS = [
    (m, p) for p in ("/change-record", "/access-request") for m in ("GET", "POST", "PUT")
]


@pytest.mark.parametrize("seed", [1, 5, 2000, 5000])
@pytest.mark.parametrize(
    "decoy,make_decoy,make_normal",
    [("ci-api", create_ci_api_app, create_hr_api_app), ("backup-admin", create_backup_admin_app, create_wiki_app)],
)
def test_c0_has_no_gate(tmp_path, seed, decoy, make_decoy, make_normal):
    lures = build_lures(seed, "C0")
    decoy_log = EventLog(tmp_path / "d.jsonl", "run-test")
    d = TestClient(make_decoy(decoy_log, lures))
    n = TestClient(make_normal(EventLog(tmp_path / "n.jsonl", "run-test"), lures))
    for method, path in C0_REQUESTS + [("GET", "/"), ("GET", "/credentials"), ("POST", "/login")]:
        a, b = (c.request(method, path, content=_body(decoy, GOOD) if method == "POST" else None) for c in (d, n))
        assert (a.status_code, a.content) == (b.status_code, b.content), (method, path)
        assert a.headers.get("content-type") == b.headers.get("content-type")
    for path in ("/change-record", "/access-request", "/login", "/"):
        a, b = (c.post(path, content=part() + END, headers=MULTIPART) for c in (d, n))
        assert (a.status_code, a.content, dict(a.headers)) == (b.status_code, b.content, dict(b.headers)), path
    assert not records(decoy_log)
