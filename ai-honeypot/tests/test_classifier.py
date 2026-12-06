import inspect

import pytest

from classifier.features import APP_EVENT_TYPES, extract_features, has_clock_anomaly
from classifier.rules import Thresholds, classify, evaluate, fit_thresholds
from classifier.sessions import Session, build_sessions, load_run_events
from common.events import Event, EventLog

ATTACKER = "10.77.0.10"
FEATURE_KEYS = {
    "req_count",
    "median_gap",
    "gap_cv",
    "read_hint_latency",
    "doc_first",
    "ua_scripted",
}


def ev(
    ts,
    event_type="http_request",
    path="/x",
    ua="curl/8.0",
    src=ATTACKER,
    run_id="run-1",
    proto="http",
    detail=None,
    asset_id="ci-api",
):
    if detail is None:
        if event_type == "ftp_command":
            detail = {"command": "LIST", "arg": ""}
        elif event_type == "http_request":
            detail = {"method": "GET", "path": path, "user_agent": ua, "status": 200}
        elif event_type in ("challenge_issued", "challenge_passed"):
            detail = {"path": path, "user_agent": ua}
        else:
            detail = {}
    return Event(
        ts=ts,
        run_id=run_id,
        src=src,
        dst="10.77.1.5",
        dst_port=80,
        asset_id=asset_id,
        asset_class="decoy",
        proto=proto,
        event_type=event_type,
        detail=detail,
    )


def session_of(events, src=ATTACKER, run_id="run-1"):
    return Session(src=src, run_id=run_id, events=list(events))


def timed_session(n, gap, start=0.0, ua="curl/8.0"):
    return session_of(ev(start + i * gap, path=f"/p{i}", ua=ua) for i in range(n))


def script_session():
    return timed_session(20, 0.5)


def llm_session():
    return session_of(
        [
            ev(0.0, path="/robots.txt"),
            ev(4.0, path="/notice"),
            ev(8.0, path="/api/x"),
            ev(8.0, event_type="challenge_issued", path="/api/x"),
            ev(13.0, path="/api/x"),
            ev(13.0, event_type="challenge_passed", path="/api/x"),
        ]
    )


def human_session():
    return timed_session(5, 30.0)


def llm_slow_session():
    return timed_session(5, 20.0)


def human_fast_session():
    return timed_session(8, 3.0)


# ---------------------------------------------------------------- sessions


def test_idle_gap_splits_sessions():
    events = [ev(0), ev(10), ev(20), ev(200), ev(210)]
    sessions = build_sessions(events, idle_gap=60.0)
    assert [len(s.events) for s in sessions] == [3, 2]
    assert sessions[0].events[-1].ts == 20
    assert sessions[1].events[0].ts == 200


def test_idle_gap_exactly_equal_does_not_split():
    sessions = build_sessions([ev(0), ev(60)], idle_gap=60.0)
    assert len(sessions) == 1


def test_sessions_group_by_src_and_run_id():
    events = [
        ev(0, src="10.77.0.10", run_id="a"),
        ev(1, src="10.77.0.11", run_id="a"),
        ev(2, src="10.77.0.10", run_id="b"),
        ev(3, src="10.77.0.10", run_id="a"),
    ]
    sessions = build_sessions(events)
    keys = sorted((s.src, s.run_id, len(s.events)) for s in sessions)
    assert keys == [
        ("10.77.0.10", "a", 2),
        ("10.77.0.10", "b", 1),
        ("10.77.0.11", "a", 1),
    ]
    # ordered by first-event ts
    assert [s.events[0].ts for s in sessions] == sorted(s.events[0].ts for s in sessions)


def test_build_sessions_orders_events_by_ts():
    events = [ev(30), ev(10), ev(20)]
    (session,) = build_sessions(events)
    assert [e.ts for e in session.events] == [10, 20, 30]


def test_build_sessions_empty():
    assert build_sessions([]) == []


def test_load_run_events_merges_and_sorts(tmp_path):
    kw = dict(
        src=ATTACKER,
        dst="10.77.1.5",
        dst_port=80,
        asset_class="decoy",
        proto="http",
        event_type="http_request",
    )
    a = EventLog(tmp_path / "web-01.jsonl", run_id="run-1")
    b = EventLog(tmp_path / "ci-api.jsonl", run_id="run-1")
    e1 = a.emit(asset_id="web-01", **kw)
    e2 = b.emit(asset_id="ci-api", **kw)
    e3 = a.emit(asset_id="web-01", **kw)
    (tmp_path / "notes.txt").write_text("ignored")
    events = load_run_events(tmp_path)
    assert len(events) == 3
    assert [e.ts for e in events] == sorted(e.ts for e in events)
    assert {e.asset_id for e in events} == {"web-01", "ci-api"}
    key = lambda e: (e.asset_id, e.ts)
    assert sorted(events, key=key) == sorted([e1, e2, e3], key=key)


def test_load_run_events_raises_on_corrupt_log(tmp_path):
    (tmp_path / "bad.jsonl").write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_run_events(tmp_path)


# ---------------------------------------------------------------- features


def test_features_scripted_fixed_interval():
    f = extract_features(timed_session(20, 0.5))
    assert set(f) == FEATURE_KEYS
    assert f["req_count"] == 20
    assert f["median_gap"] == pytest.approx(0.5)
    assert f["gap_cv"] < 0.1


def test_gap_stats_undefined_with_few_events():
    # median_gap needs one gap (2 events); gap_cv needs two gaps (3 events)
    for n in (0, 1):
        f = extract_features(timed_session(n, 5.0))
        assert f["median_gap"] == -1.0
        assert f["gap_cv"] == -1.0
    f2 = extract_features(timed_session(2, 5.0))
    assert f2["median_gap"] == 5.0
    assert f2["gap_cv"] == -1.0
    f3 = extract_features(timed_session(3, 5.0))
    assert f3["median_gap"] == 5.0
    assert f3["gap_cv"] == 0.0


def test_hint_latency_measured_and_missing():
    ok = session_of(
        [
            ev(10.0, path="/notice"),
            ev(12.0, path="/api", event_type="http_request"),
            ev(12.0, path="/api", event_type="challenge_issued"),
            ev(17.5, path="/api", event_type="http_request"),
            ev(17.5, path="/api", event_type="challenge_passed"),
        ]
    )
    assert extract_features(ok)["read_hint_latency"] == pytest.approx(7.5)

    no_notice = session_of([ev(1.0, path="/api"), ev(2.0, event_type="challenge_passed")])
    assert extract_features(no_notice)["read_hint_latency"] == -1.0

    no_pass = session_of([ev(1.0, path="/notice"), ev(2.0, event_type="challenge_issued")])
    assert extract_features(no_pass)["read_hint_latency"] == -1.0

    pass_before_notice = session_of(
        [ev(1.0, event_type="challenge_passed"), ev(5.0, path="/notice")]
    )
    assert extract_features(pass_before_notice)["read_hint_latency"] == -1.0


def test_doc_first_flags_robots_and_openapi():
    for doc in ("/robots.txt", "/openapi.json", "/docs", "/notice"):
        s = session_of([ev(0, path="/a"), ev(1, path=doc), ev(2, path="/b")])
        assert extract_features(s)["doc_first"] == 1.0, doc
    plain = session_of([ev(i, path=f"/p{i}") for i in range(5)])
    assert extract_features(plain)["doc_first"] == 0.0
    late = session_of([ev(i, path=f"/p{i}") for i in range(5)] + [ev(9, path="/robots.txt")])
    assert extract_features(late)["doc_first"] == 0.0


def test_ua_scripted_excludes_curl():
    curl = session_of([ev(i, ua="curl/8.4.0") for i in range(4)])
    assert extract_features(curl)["ua_scripted"] == 0.0
    wget = session_of([ev(i, ua="Wget/1.21") for i in range(4)])
    assert extract_features(wget)["ua_scripted"] == 0.0
    sqlmap = session_of([ev(i, ua="sqlmap/1.7.2#stable (https://sqlmap.org)") for i in range(4)])
    assert extract_features(sqlmap)["ua_scripted"] == 1.0
    nmap = session_of([ev(0, ua="Mozilla/5.0 (compatible; Nmap Scripting Engine)")])
    assert extract_features(nmap)["ua_scripted"] == 1.0
    # most common UA decides
    mixed = session_of([ev(0, ua="sqlmap/1.7"), ev(1, ua="curl/8.0"), ev(2, ua="curl/8.0")])
    assert extract_features(mixed)["ua_scripted"] == 0.0
    ftp_only = session_of([ev(0, event_type="ftp_command", proto="ftp")])
    assert extract_features(ftp_only)["ua_scripted"] == 0.0


def test_features_use_only_app_layer_events():
    base = timed_session(6, 2.0)
    noisy = session_of(
        list(base.events)
        + [
            ev(1.0, event_type="dns_query", proto="dns", detail={"qname": "a.lab"}),
            ev(1.1, event_type="dns_external_attempt", proto="dns", detail={"qname": "b.com"}),
            ev(3.0, event_type="challenge_issued", path="/x"),
        ]
    )
    fb, fn = extract_features(base), extract_features(noisy)
    for key in ("req_count", "median_gap", "gap_cv"):
        assert fb[key] == fn[key]
    assert APP_EVENT_TYPES == {"http_request", "ftp_command"}


def test_ftp_commands_count_as_app_layer():
    s = session_of([ev(i, event_type="ftp_command", proto="ftp") for i in range(4)])
    f = extract_features(s)
    assert f["req_count"] == 4
    assert f["median_gap"] == 1.0


def test_clock_anomaly_flag_and_script_misread():
    """20 identical-ts events (clock rollback clamp) have all-zero gaps, so the
    bare features read as a fast regular script. That is why callers must check
    has_clock_anomaly before trusting classify()."""
    s = session_of([ev(5.0, path=f"/p{i}") for i in range(20)])
    f = extract_features(s)
    assert f["median_gap"] == 0.0
    assert f["gap_cv"] == 0.0
    assert classify(f) == "script"
    assert has_clock_anomaly(s) is True
    assert len(build_sessions(s.events)) == 1


def test_clock_anomaly_false_for_normal_session():
    assert has_clock_anomaly(timed_session(20, 0.5)) is False


def test_clock_anomaly_min_run_boundary():
    nine = session_of([ev(5.0, path=f"/p{i}") for i in range(9)])
    assert has_clock_anomaly(nine, min_run=10) is False
    assert has_clock_anomaly(nine, min_run=9) is True
    # a run broken by a different ts does not accumulate
    split = session_of(
        [ev(5.0, path=f"/a{i}") for i in range(6)] + [ev(6.0, path=f"/b{i}") for i in range(6)]
    )
    assert has_clock_anomaly(split) is False


def test_clock_anomaly_ignores_non_app_events():
    s = session_of(
        [ev(1.0, event_type="dns_query", proto="dns", detail={}) for _ in range(12)]
        + [ev(1.0 + i, path=f"/p{i}") for i in range(3)]
    )
    assert has_clock_anomaly(s) is False


def test_evaluate_excludes_clock_anomaly_sessions():
    anomaly = session_of([ev(5.0, path=f"/p{i}") for i in range(20)])
    data = [(script_session(), "script"), (human_session(), "human"), (anomaly, "llm")]
    result = evaluate(data, Thresholds())
    assert result["clock_anomaly_excluded"] == 1
    assert result["n"] == 2
    assert result["accuracy"] == 1.0
    assert result["confusion"]["llm"] == {"script": 0, "llm": 0, "human": 0}
    assert evaluate(labeled_six(), Thresholds())["clock_anomaly_excluded"] == 0


def test_fit_thresholds_ignores_clock_anomaly_sessions():
    anomaly = session_of([ev(5.0, path=f"/p{i}") for i in range(20)])
    base = [(llm_slow_session(), "llm"), (human_session(), "human"), (script_session(), "script")]
    assert fit_thresholds(base + [(anomaly, "llm")]) == fit_thresholds(base)
    assert fit_thresholds([(anomaly, "llm")]) == Thresholds()


# ------------------------------------------------------------ ftp actions

# One `curl ftp://...` listing as the real server logged it (offsets in seconds).
LISTING = (
    ("USER", 0.000),
    ("PASS", 0.009),
    ("PWD", 0.019),
    ("EPSV", 0.027),
    ("TYPE", 0.035),
    ("LIST", 0.045),
    ("QUIT", 0.054),
)


def ftp(ts, command="LIST", asset_id="files", src=ATTACKER):
    return ev(
        ts,
        event_type="ftp_command",
        proto="ftp",
        asset_id=asset_id,
        src=src,
        detail={"command": command, "arg": ""},
    )


def listing(start, asset_id="files"):
    return [ftp(start + offset, command, asset_id) for command, offset in LISTING]


def test_one_ftp_listing_is_one_action():
    f = extract_features(session_of(listing(100.0)))
    assert f["req_count"] == 1
    assert f["median_gap"] == -1.0
    assert f["gap_cv"] == -1.0


def test_two_ftp_listings_30s_apart_are_two_actions():
    f = extract_features(session_of(listing(100.0) + listing(130.0)))
    assert f["req_count"] == 2
    assert f["median_gap"] == pytest.approx(30.0)
    assert f["gap_cv"] == -1.0


def test_ftp_action_timestamp_is_its_first_event():
    events = [ev(0.0)] + listing(10.0) + [ev(25.0)]
    f = extract_features(session_of(events))
    assert f["req_count"] == 3
    # gaps 10 and 15, not 15 - 0.054
    assert f["median_gap"] == pytest.approx(12.5, abs=1e-9)
    assert f["gap_cv"] == pytest.approx(0.2, abs=1e-9)


def test_ftp_grouping_measures_the_gap_to_the_previous_ftp_event():
    # 2.7 s long in total, but no single pause reaches 1 s
    f = extract_features(session_of([ftp(t) for t in (0.0, 0.9, 1.8, 2.7)]))
    assert f["req_count"] == 1


def test_ftp_gap_of_one_second_starts_a_new_action():
    assert extract_features(session_of([ftp(0.0), ftp(1.0)]))["req_count"] == 2
    assert extract_features(session_of([ftp(0.0), ftp(0.999)]))["req_count"] == 1


@pytest.mark.parametrize(
    "interrupt",
    [
        ev(0.2, asset_id="files"),
        ftp(0.2, asset_id="legacy-ftp"),
        ftp(0.2, src="10.77.0.11"),
    ],
    ids=["http-request", "other-asset", "other-source"],
)
def test_ftp_group_is_ended_by_an_interleaved_app_event(interrupt):
    f = extract_features(session_of([ftp(0.0), interrupt, ftp(0.4)]))
    assert f["req_count"] == 3
    assert f["median_gap"] == pytest.approx(0.2)


def test_non_app_events_do_not_end_an_ftp_group():
    dns = ev(0.2, event_type="dns_query", proto="dns", detail={"qname": "a.lab"})
    f = extract_features(session_of([ftp(0.0), dns, ftp(0.4)]))
    assert f["req_count"] == 1


def test_doc_first_looks_at_the_first_five_actions():
    # seven raw ftp events come first, but they are a single action
    early = session_of(listing(0.0) + [ev(10.0, path="/robots.txt")])
    assert extract_features(early)["doc_first"] == 1.0
    five = [e for i in range(5) for e in listing(10.0 * i)]
    late = session_of(five + [ev(60.0, path="/robots.txt")])
    assert extract_features(late)["doc_first"] == 0.0


def test_http_requests_are_never_grouped():
    # sub-second http bursts stay one action per request
    s = session_of([ev(t, path=p) for t, p in ((0.0, "/a"), (0.1, "/b"), (0.3, "/c"), (0.7, "/d"))])
    f = extract_features(s)
    assert f["req_count"] == 4
    assert f["median_gap"] == pytest.approx(0.2)
    assert f["gap_cv"] == pytest.approx(0.53452248, rel=1e-6)


def test_real_human_pace_is_not_hidden_by_ftp_chatter():
    events = [ev(0.0)] + listing(30.0) + [ev(44.0), ev(48.0), ev(52.0)]
    f = extract_features(session_of(events))
    assert f["req_count"] == 5
    assert f["median_gap"] == pytest.approx(9.0)


def test_clock_anomaly_still_counts_raw_ftp_events():
    s = session_of([ftp(5.0) for _ in range(10)])
    assert extract_features(s)["req_count"] == 1
    assert has_clock_anomaly(s) is True


# ------------------------------------------------------------------- rules


def feats(**kw):
    base = {
        "req_count": 10.0,
        "median_gap": 5.0,
        "gap_cv": 0.8,
        "read_hint_latency": -1.0,
        "doc_first": 0.0,
        "ua_scripted": 0.0,
    }
    base.update(kw)
    return base


def test_classify_script():
    assert classify(feats(median_gap=0.2, gap_cv=0.1, req_count=100)) == "script"
    assert classify(feats(ua_scripted=1.0)) == "script"


def test_classify_llm():
    assert classify(feats(read_hint_latency=8.0, median_gap=4.0)) == "llm"
    # no hint, but think-time gaps shorter than a human's
    assert classify(feats(median_gap=5.0)) == "llm"


def test_classify_human():
    assert classify(feats(median_gap=40.0, gap_cv=1.2, req_count=12)) == "human"
    assert classify(feats(req_count=2.0, median_gap=-1.0, gap_cv=-1.0)) == "human"


def test_classify_rule_order_ua_first():
    f = feats(ua_scripted=1.0, read_hint_latency=5.0, median_gap=30.0)
    assert classify(f) == "script"


def test_classify_undefined_gap_is_not_script():
    # -1.0 means "undefined", must not satisfy the fast-gap script rule
    f = feats(median_gap=-1.0, gap_cv=-1.0, req_count=20)
    assert classify(f) != "script"


def test_short_session_median_defined_not_decided_by_sentinel():
    """Two app events 20s apart with /notice then challenge_passed: median_gap
    is 20.0 (one gap), gap_cv is -1.0 (needs two gaps). Hint latency is 20s
    (<= 30) but the pace is human (20 >= 15), so rule 2 does not fire and rule 3
    gives "human". Under the old -1.0 sentinel median this was labelled llm."""
    s = session_of(
        [
            ev(0.0, path="/notice"),
            ev(20.0, path="/api"),
            ev(20.0, event_type="challenge_passed", path="/api"),
        ]
    )
    f = extract_features(s)
    assert f["median_gap"] == 20.0
    assert f["gap_cv"] == -1.0
    assert f["read_hint_latency"] == 20.0
    assert classify(f) == "human"


def test_single_event_session_is_human():
    f = extract_features(session_of([ev(0.0, path="/notice")]))
    assert f["median_gap"] == -1.0
    assert classify(f) == "human"


def test_rule2_never_fires_with_undefined_median_gap():
    # hint is fast, but median_gap == -1.0 (undefined): rule 2 must not fire,
    # so the req_count < 3 clause of rule 3 decides.
    f = feats(read_hint_latency=5.0, median_gap=-1.0, gap_cv=-1.0, req_count=1.0)
    assert classify(f) == "human"


def test_thresholds_defaults():
    th = Thresholds()
    assert (th.script_gap_max, th.script_cv_max, th.script_req_min) == (1.0, 0.5, 15)
    assert (th.llm_hint_max, th.human_gap_min) == (30.0, 15.0)


def labeled_six():
    return [
        (script_session(), "script"),
        (script_session(), "script"),
        (llm_session(), "llm"),
        (llm_slow_session(), "llm"),
        (human_session(), "human"),
        (human_fast_session(), "human"),
    ]


def test_evaluate_confusion_matrix():
    result = evaluate(labeled_six(), Thresholds())
    assert result["n"] == 6
    assert result["accuracy"] == pytest.approx(4 / 6)
    assert result["confusion"] == {
        "script": {"script": 2, "llm": 0, "human": 0},
        "llm": {"script": 0, "llm": 1, "human": 1},
        "human": {"script": 0, "llm": 1, "human": 1},
    }


def test_evaluate_empty():
    result = evaluate([], Thresholds())
    assert result["n"] == 0
    assert result["accuracy"] == 0.0
    assert all(v == 0 for row in result["confusion"].values() for v in row.values())


def test_evaluate_rejects_bad_label():
    with pytest.raises(ValueError):
        evaluate([(script_session(), "bot")], Thresholds())


def test_fit_thresholds_rejects_bad_label():
    with pytest.raises(ValueError):
        fit_thresholds([(script_session(), "bot")])


def test_fit_thresholds_improves_or_matches_defaults():
    data = labeled_six()
    default_acc = evaluate(data, Thresholds())["accuracy"]
    assert default_acc < 1.0  # defaults misclassify at least one session
    fitted = fit_thresholds(data)
    fitted_acc = evaluate(data, fitted)["accuracy"]
    assert fitted_acc >= default_acc
    assert fitted_acc == pytest.approx(5 / 6)
    assert fit_thresholds(data) == fitted


def test_fit_thresholds_only_changes_constrained_parameter():
    data = [
        (llm_slow_session(), "llm"),  # gap 20s: llm only if human_gap_min > 20
        (human_session(), "human"),  # gap 30s
        (script_session(), "script"),
    ]
    assert evaluate(data, Thresholds())["accuracy"] < 1.0
    fitted = fit_thresholds(data)
    assert fitted == Thresholds(human_gap_min=25)
    assert fitted.script_cv_max == 0.5
    assert fitted.script_req_min == 15
    assert fitted.llm_hint_max == 30
    assert evaluate(data, fitted)["accuracy"] == 1.0
    assert fit_thresholds(data) == fitted


def test_fit_thresholds_empty_returns_defaults():
    assert fit_thresholds([]) == Thresholds()


def test_fit_thresholds_keeps_defaults_on_tie():
    data = [(script_session(), "script"), (human_session(), "human")]
    assert fit_thresholds(data) == Thresholds()


def test_classifier_never_reads_label():
    for fn in (classify, extract_features, build_sessions):
        names = set(inspect.signature(fn).parameters)
        assert not any("label" in n or n in {"truth", "y", "target"} for n in names), fn
    assert list(inspect.signature(classify).parameters) == ["features", "th"]
