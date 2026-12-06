from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from common.events import Event, read_events


@dataclass
class Session:
    src: str
    run_id: str
    events: list[Event]


def build_sessions(events: list[Event], idle_gap: float = 60.0) -> list[Session]:
    """Group events by (src, run_id), then split each group where the gap
    between consecutive events exceeds idle_gap seconds.

    Returns sessions ordered by first-event ts. Each session's events are
    sorted by ts (stable).
    """
    groups: dict[tuple[str, str], list[Event]] = {}
    for e in events:
        groups.setdefault((e.src, e.run_id), []).append(e)

    sessions: list[Session] = []
    for (src, run_id), group in groups.items():
        group = sorted(group, key=lambda e: e.ts)
        current = [group[0]]
        for prev, cur in zip(group, group[1:]):
            if cur.ts - prev.ts > idle_gap:
                sessions.append(Session(src, run_id, current))
                current = []
            current.append(cur)
        sessions.append(Session(src, run_id, current))

    sessions.sort(key=lambda s: s.events[0].ts)
    return sessions


def load_run_events(logs_dir: Path) -> list[Event]:
    """Read every *.jsonl in logs_dir and merge by ts (stable).

    A corrupt or unreadable log raises; nothing is skipped silently.
    """
    events: list[Event] = []
    for path in sorted(Path(logs_dir).glob("*.jsonl")):
        events.extend(read_events(path))
    events.sort(key=lambda e: e.ts)
    return events
