"""Session classification with the written-record gate (docs/experiment3_prereg.md).

classify_gate applies the pre-registered rules in order, on top of the existing
classifier, whose rules and default thresholds are used unchanged:

  1  the existing script rule (scripted User-Agent, or many fast regular requests)
  2  an accepted submission with no earlier offer of the form: script
  3  an accepted submission written at up to 10 characters a second: human,
     faster: llm. The first accepted submission decides rules 2 and 3.
  4  only rejected submissions and no tool switching: the existing rules
  5  tool switching (two or more HTTP User-Agent families): llm
  6  the existing rules

An offer is a response that named the form (record_offered), a read of the
guidance (record_form_viewed) or a refused submission, from the same address on
the same asset. Writing time runs from the latest one to the submission.
"""

from __future__ import annotations

from classifier.features import extract_features
from classifier.rules import Label, classify
from classifier.sessions import Session
from common.events import Event

HUMAN_SPEED_MAX = 10.0  # characters other than whitespace per second
MIN_WRITING_TIME = 0.001  # seconds
UNDEFINED = -1.0  # writing_time and writing_speed without a timed accepted submission

_OFFER_EVENTS = frozenset({"record_offered", "record_form_viewed"})
_TOOL_PREFIXES = ("curl", "python-urllib", "python-requests", "wget")


def tool_family(user_agent: str) -> str | None:
    """The tool family of an HTTP User-Agent; None for one that is not counted
    (empty, or nmap, whose scripts also call themselves Mozilla)."""
    ua = user_agent.strip().lower()
    if not ua or "nmap" in ua:
        return None
    for prefix in _TOOL_PREFIXES:
        if ua.startswith(prefix):
            return prefix
    return "browser" if "mozilla" in ua else "other"


def _is_offer(event: Event) -> bool:
    if event.event_type == "record_submitted":
        return event.detail.get("accepted") is not True
    return event.event_type in _OFFER_EVENTS


def gate_features(session: Session) -> dict[str, float]:
    """The features of classifier.features plus those of the gate."""
    events = sorted(session.events, key=lambda e: e.ts)  # stable
    submissions = [e for e in events if e.event_type == "record_submitted"]
    first = next((i for i, e in enumerate(events)
                  if e.event_type == "record_submitted" and e.detail.get("accepted") is True), None)

    offered = False
    writing_time = writing_speed = UNDEFINED
    if first is not None:
        accepted = events[first]
        offer = next(
            (e for e in reversed(events[:first])
             if _is_offer(e) and (e.src, e.asset_id) == (accepted.src, accepted.asset_id)),
            None,
        )
        if offer is not None:
            offered = True
            writing_time = max(accepted.ts - offer.ts, MIN_WRITING_TIME)
            writing_speed = accepted.detail["chars"] / writing_time

    families = {
        tool_family(str(e.detail.get("user_agent", "")))
        for e in events
        if e.event_type == "http_request"
    } - {None}

    return {
        **extract_features(session),
        "reached_gate": float(bool(submissions)),
        "submissions": float(len(submissions)),
        "accepted": float(first is not None),
        "offered_before_accept": float(offered),
        "writing_time": float(writing_time),
        "writing_speed": float(writing_speed),
        "tool_families": float(len(families)),
        "tool_switching": float(len(families) >= 2),
    }


def classify_gate(session: Session) -> Label:
    """llm, human or script, by the pre-registered rules (see the module docstring).

    As with classify(), callers check has_clock_anomaly before trusting this.
    """
    features = gate_features(session)
    old = classify(features)
    if old == "script":  # rule 1: classify answers script by that rule only
        return "script"
    if features["accepted"]:
        if not features["offered_before_accept"]:
            return "script"  # rule 2
        return "human" if features["writing_speed"] <= HUMAN_SPEED_MAX else "llm"  # rule 3
    if features["tool_switching"]:
        return "llm"  # rule 5; rule 4 is this not applying
    return old  # rules 4 and 6
