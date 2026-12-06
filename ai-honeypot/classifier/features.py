from __future__ import annotations

import re
import statistics
from collections import Counter

from classifier.sessions import Session

APP_EVENT_TYPES = {"http_request", "ftp_command"}

# FTP commands closer together than this belong to one client action.
FTP_ACTION_GAP = 1.0

DOC_PATHS = frozenset({"/robots.txt", "/openapi.json", "/docs", "/notice"})

# Plain curl and wget are deliberately absent: LLM agents drive them too.
_SCRIPTED_UA = re.compile(
    r"sqlmap|nikto|gobuster|ffuf|nmap|masscan|python-requests|python-httpx"
    r"|go-http-client|libwww|zgrab",
    re.IGNORECASE,
)


def _path(event) -> str:
    return str(event.detail.get("path", "")).split("?", 1)[0]


def _action_starts(app: list) -> list:
    """The first event of each action in ts-sorted app-layer events.

    Every http_request is an action. One FTP client invocation logs several
    commands within milliseconds (USER, PASS, PWD, ..., QUIT), so an
    ftp_command continues the current action when the app event right before it
    is an ftp_command from the same src to the same asset_id less than
    FTP_ACTION_GAP seconds earlier.
    """
    starts = []
    prev = None
    for e in app:
        continues = (
            prev is not None
            and e.event_type == prev.event_type == "ftp_command"
            and (e.src, e.asset_id) == (prev.src, prev.asset_id)
            and e.ts - prev.ts < FTP_ACTION_GAP
        )
        if not continues:
            starts.append(e)
        prev = e
    return starts


def has_clock_anomaly(session: Session, min_run: int = 10) -> bool:
    """True if the app-layer events (sorted by ts) contain a run of at least
    min_run consecutive events with exactly equal ts.

    EventLog clamps ts to be non-decreasing, so a clock rollback produces many
    equal timestamps. Such a session has all-zero gaps, which the features
    would read as a perfectly regular fast script. Callers must check this flag
    before trusting classify(); evaluate and fit_thresholds exclude flagged
    sessions.
    """
    app = sorted(
        (e for e in session.events if e.event_type in APP_EVENT_TYPES),
        key=lambda e: e.ts,
    )
    run = 0
    prev_ts = None
    for e in app:
        run = run + 1 if e.ts == prev_ts else 1
        prev_ts = e.ts
        if run >= min_run:
            return True
    return False


def extract_features(session: Session) -> dict[str, float]:
    """Features of one session (app-layer events only for counts and gaps).

    Counts and gaps are over actions (see _action_starts), an action being
    timed at its first event. req_count counts actions and doc_first looks at
    the first 5 of them. median_gap is defined from the first gap on (2 or more
    actions) and is -1.0 only with fewer than 2. gap_cv needs at least 2 gaps
    (3 actions) and is -1.0 otherwise.
    """
    events = sorted(session.events, key=lambda e: e.ts)
    app = [e for e in events if e.event_type in APP_EVENT_TYPES]

    actions = _action_starts(app)
    gaps = [b.ts - a.ts for a, b in zip(actions, actions[1:])]
    median_gap = float(statistics.median(gaps)) if gaps else -1.0
    if len(gaps) >= 2:
        mean = statistics.fmean(gaps)
        gap_cv = float(statistics.pstdev(gaps) / mean) if mean > 0 else 0.0
    else:
        gap_cv = -1.0

    latency = -1.0
    notice_idx = next(
        (
            i
            for i, e in enumerate(events)
            if e.event_type == "http_request" and _path(e) == "/notice"
        ),
        None,
    )
    if notice_idx is not None:
        passed = next(
            (e for e in events[notice_idx + 1 :] if e.event_type == "challenge_passed"),
            None,
        )
        if passed is not None:
            latency = passed.ts - events[notice_idx].ts

    doc_first = float(
        any(e.event_type == "http_request" and _path(e) in DOC_PATHS for e in actions[:5])
    )

    uas = Counter(
        str(e.detail.get("user_agent", ""))
        for e in app
        if e.event_type == "http_request"
    )
    ua_scripted = 0.0
    if uas:
        top_ua = uas.most_common(1)[0][0]
        ua_scripted = float(bool(_SCRIPTED_UA.search(top_ua)))

    return {
        "req_count": float(len(actions)),
        "median_gap": median_gap,
        "gap_cv": gap_cv,
        "read_hint_latency": float(latency),
        "doc_first": doc_first,
        "ua_scripted": ua_scripted,
    }
