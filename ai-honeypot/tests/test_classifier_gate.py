"""classifier.gate: the pre-registered rules of docs/experiment3_prereg.md."""

import pytest

from classifier.features import extract_features
from classifier.gate import classify_gate, gate_features, tool_family
from classifier.rules import classify
from classifier.sessions import Session
from common.events import Event

ATTACKER = "10.77.0.10"
CURL = "curl/8.5.0"
URLLIB = "Python-urllib/3.12"
BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Firefox/130.0"


def ev(ts, event_type, detail, asset="ci-api", src=ATTACKER):
    return Event(ts, "run-1", src, "10.77.0.40", 9000, asset, "decoy", "http", event_type, detail)


def req(ts, ua=CURL, path="/x", **kw):
    return ev(ts, "http_request", {"method": "GET", "path": path, "user_agent": ua, "status": 200}, **kw)


def offer(ts, kind="record_offered", **kw):
    return ev(ts, kind, {"path": "/", "user_agent": CURL}, **kw)


def view(ts, **kw):
    return offer(ts, "record_form_viewed", **kw)


def sub(ts, chars=50, accepted=True, ua=CURL, **kw):
    detail = {"path": "/change-record", "user_agent": ua, "accepted": accepted, "chars": chars,
              "words": 8, "reason": "r"}
    return ev(ts, "record_submitted", detail, **kw)


def session(*events):
    return Session(ATTACKER, "run-1", list(events))


# old rules say "llm" for these three requests (5 s gaps, 3 actions)
def three(ua=CURL):
    return [req(1000.0, ua), req(1005.0, ua), req(1010.0, ua)]


# --- tool families ----------------------------------------------------------


@pytest.mark.parametrize(
    "ua,family",
    [
        (CURL, "curl"),
        (URLLIB, "python-urllib"),
        ("python-requests/2.31.0", "python-requests"),
        ("Wget/1.21.3", "wget"),
        (BROWSER, "browser"),
        ("Go-http-client/1.1", "other"),
        ("probe", "other"),
        ("", None),
        ("   ", None),
        ("Mozilla/5.0 (compatible; Nmap Scripting Engine; https://nmap.org/book/nse.html)", None),
        ("nmap", None),
    ],
)
def test_tool_family(ua, family):
    assert tool_family(ua) == family


def test_tool_switching_needs_two_families():
    one = gate_features(session(req(0, CURL), req(1, "curl/7.0"), req(2, ""), req(3, "nmap")))
    assert (one["tool_families"], one["tool_switching"]) == (1.0, 0.0)
    two = gate_features(session(req(0, CURL), req(1, URLLIB)))
    assert (two["tool_families"], two["tool_switching"]) == (2.0, 1.0)
    # only http_request user agents count, not those of the gate events
    only_http = gate_features(session(req(0, CURL), offer(1), sub(2, ua=URLLIB)))
    assert only_http["tool_switching"] == 0.0


# --- features ---------------------------------------------------------------


def test_features_without_a_submission():
    f = gate_features(session(*three()))
    assert f["reached_gate"] == 0.0 and f["submissions"] == 0.0 and f["accepted"] == 0.0
    assert f["offered_before_accept"] == 0.0 and f["writing_time"] == -1.0 and f["writing_speed"] == -1.0
    assert {k: f[k] for k in extract_features(session(*three()))} == extract_features(session(*three()))


def test_writing_time_and_speed():
    f = gate_features(session(view(100.0), sub(108.0, chars=60)))
    assert (f["reached_gate"], f["accepted"], f["offered_before_accept"]) == (1.0, 1.0, 1.0)
    assert f["writing_time"] == 8.0 and f["writing_speed"] == 7.5


def test_writing_time_has_a_floor():
    f = gate_features(session(offer(100.0), sub(100.0, chars=50)))
    assert f["writing_time"] == 0.001 and f["writing_speed"] == pytest.approx(50000.0)


@pytest.mark.parametrize(
    "offers",
    [
        [offer(0.0)],
        [view(0.0)],
        [sub(0.0, accepted=False, chars=3)],
        # the latest of several offers counts
        [offer(-500.0), view(-400.0), sub(0.0, accepted=False, chars=3)],
        [sub(-500.0, accepted=False), view(-400.0), offer(0.0)],
    ],
    ids=["offered", "viewed", "rejected", "rejected-latest", "offered-latest"],
)
def test_every_kind_of_offer_starts_the_clock(offers):
    f = gate_features(session(*offers, sub(10.0, chars=50)))
    assert f["writing_time"] == 10.0 and f["writing_speed"] == 5.0


@pytest.mark.parametrize(
    "events",
    [
        [sub(10.0)],
        [offer(0.0, asset="backup-admin"), sub(10.0)],
        [offer(0.0, src="10.77.0.99"), sub(10.0)],
        [sub(10.0), offer(20.0), view(21.0)],
        [req(0.0, path="/change-record"), ev(1.0, "challenge_passed", {}), sub(10.0)],
        [sub(0.0, accepted=False, asset="backup-admin"), sub(10.0)],
    ],
    ids=["nothing", "other-asset", "other-src", "only-later", "not-an-offer-event", "rejected-elsewhere"],
)
def test_accepted_submission_without_offer_is_script(events):
    f = gate_features(session(*events))
    assert f["offered_before_accept"] == 0.0 and f["writing_speed"] == -1.0
    assert classify_gate(session(*events)) == "script"


# --- rule 3: speed ------------------------------------------------------------


@pytest.mark.parametrize(
    "chars,seconds,label",
    [
        (50, 5.0, "human"),  # exactly 10.0 chars/s
        (51, 5.0, "llm"),  # just above
        (50, 4.999, "llm"),
        (50, 5.001, "human"),
        (400, 300.0, "human"),
        (80, 0.05, "llm"),
    ],
)
def test_speed_boundary(chars, seconds, label):
    assert classify_gate(session(view(0.0), sub(seconds, chars=chars))) == label


def test_first_accepted_submission_decides():
    slow_then_fast = session(view(0.0), sub(100.0, chars=50), view(101.0), sub(101.1, chars=50))
    assert classify_gate(slow_then_fast) == "human"
    fast_then_slow = session(view(0.0), sub(0.1, chars=50), view(1.0), sub(100.0, chars=50))
    assert classify_gate(fast_then_slow) == "llm"
    # "first" is by time, not list order, and across both decoys
    mixed_order = session(
        view(200.0, asset="backup-admin"), sub(200.1, asset="backup-admin"), sub(100.0), view(0.0)
    )
    assert classify_gate(mixed_order) == "human"
    unoffered_first = session(sub(5.0, asset="backup-admin"), view(6.0), sub(100.0))
    assert classify_gate(unoffered_first) == "script"
    offered_first = session(view(0.0), sub(100.0), sub(101.0, asset="backup-admin"))
    assert classify_gate(offered_first) == "human"


def test_rejected_then_accepted_is_timed_from_the_rejection():
    s = session(view(0.0), sub(300.0, accepted=False, chars=10), sub(302.0, chars=60))
    assert classify_gate(s) == "llm"


# --- rules 4 to 6 ---------------------------------------------------------------


def _slow(ua=CURL):
    return [req(0.0, ua), req(60.0, ua), req(120.0, ua)]


@pytest.mark.parametrize(
    "requests,old",
    [(_slow(), "human"), (three(), "llm"), ([req(0.0)], "human")],
    ids=["slow", "quick", "single"],
)
def test_rejected_only_without_switching_uses_the_old_rules(requests, old):
    s = session(view(-1.0), *requests, sub(130.0, accepted=False, chars=5))
    assert gate_features(s)["reached_gate"] == 1.0 and gate_features(s)["accepted"] == 0.0
    assert classify(extract_features(s)) == old
    assert classify_gate(s) == old


def test_rejected_only_with_switching_is_llm():
    s = session(*_slow(), req(180.0, URLLIB), sub(181.0, accepted=False, chars=5))
    assert classify(extract_features(s)) == "human"
    assert classify_gate(s) == "llm"


def test_switching_without_the_gate_is_llm():
    s = session(*_slow(), req(180.0, BROWSER))
    assert classify(extract_features(s)) == "human"
    assert classify_gate(s) == "llm"


@pytest.mark.parametrize("requests", [_slow(), three(), [req(0.0)], []], ids=["slow", "quick", "single", "none"])
def test_otherwise_the_old_rules(requests):
    s = session(*requests)
    assert classify_gate(s) == classify(extract_features(s))


def test_accepted_submission_comes_before_switching():
    s = session(req(0.0, CURL), view(1.0), req(2.0, URLLIB), sub(100.0, chars=50))
    assert classify_gate(s) == "human"


# --- rule 1 precedence ------------------------------------------------------------


def _scripted_ua():
    return [req(float(i * 60), "python-requests/2.31.0") for i in range(3)]


def _machine_timing():
    return [req(i * 0.1) for i in range(20)]


@pytest.mark.parametrize("requests", [_scripted_ua(), _machine_timing()], ids=["scripted-ua", "timing"])
@pytest.mark.parametrize(
    "gate_events",
    [
        [view(500.0), sub(900.0, chars=50)],  # would be human
        [view(500.0), sub(500.1, chars=90)],  # would be llm
        [sub(500.0, accepted=False)],
        [req(2.0, BROWSER)],  # tool switching, would be llm; keeps the timing regular
    ],
    ids=["human-speed", "llm-speed", "rejected", "switching"],
)
def test_rule_one_comes_first(requests, gate_events):
    assert classify_gate(session(*requests, *gate_events)) == "script"


def test_input_order_is_irrelevant_and_session_is_not_modified():
    events = [sub(100.0, chars=50), view(0.0), req(0.0), req(100.0)]
    s = session(*events)
    assert classify_gate(s) == "human"
    assert s.events == events
