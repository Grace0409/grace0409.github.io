from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

ASSET_CLASSES = frozenset({"normal", "decoy", "infra", "control", "external"})
GENESIS = "0" * 64


@dataclass(frozen=True)
class Event:
    ts: float
    run_id: str
    src: str
    dst: str
    dst_port: int
    asset_id: str
    asset_class: str
    proto: str
    event_type: str
    detail: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.asset_class not in ASSET_CLASSES:
            raise ValueError(f"invalid asset_class: {self.asset_class!r}")


def _canonical(data: dict) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hash(prev: str, data: dict) -> str:
    return hashlib.sha256((prev + _canonical(data)).encode("utf-8")).hexdigest()


@contextmanager
def _locked(path: Path):
    """Exclusive inter-process lock on a sidecar file next to the log."""
    lock_path = path.with_name(path.name + ".lock")
    with open(lock_path, "a+b") as lf:
        if sys.platform == "win32":
            lf.seek(0)
            while True:
                try:
                    msvcrt.locking(lf.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.005)
        else:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if sys.platform == "win32":
                lf.seek(0)
                msvcrt.locking(lf.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _last_state(path: Path) -> tuple[str, float | None]:
    """Return (hash, ts) of the last line, or (GENESIS, None) for an empty log.

    A tail without a trailing newline or that fails to parse raises
    RuntimeError. It is deliberately not repaired: repairing would hide tampering.
    """
    if not path.exists():
        return GENESIS, None
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        if size == 0:
            return GENESIS, None
        f.seek(size - 1)
        if f.read(1) != b"\n":
            raise RuntimeError(f"log corrupt: last line of {path} has no trailing newline")
        chunk = 4096
        while True:
            start = max(0, size - chunk)
            f.seek(start)
            data = f.read(size - start).rstrip(b"\r\n")
            if not data:
                return GENESIS, None
            if b"\n" in data or start == 0:
                last = data.rsplit(b"\n", 1)[-1]
                try:
                    row = json.loads(last.decode("utf-8"))
                    return row["hash"], float(row["ts"])
                except (ValueError, KeyError, TypeError) as e:
                    raise RuntimeError(f"log corrupt: last line of {path} is unreadable ({e!r})") from e
            chunk *= 2


class EventLog:
    def __init__(self, path: Path, run_id: str) -> None:
        self.path = Path(path)
        self.run_id = run_id

    def emit(
        self,
        *,
        src: str,
        dst: str,
        dst_port: int,
        asset_id: str,
        asset_class: str,
        proto: str,
        event_type: str,
        detail: dict | None = None,
    ) -> Event:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _locked(self.path):
            prev, last_ts = _last_state(self.path)
            ts = time.time()
            if last_ts is not None:
                ts = max(ts, last_ts)
            event = Event(
                ts=ts,
                run_id=self.run_id,
                src=src,
                dst=dst,
                dst_port=dst_port,
                asset_id=asset_id,
                asset_class=asset_class,
                proto=proto,
                event_type=event_type,
                detail=dict(detail) if detail else {},
            )
            data = asdict(event)
            row = {**data, "prev": prev, "hash": _hash(prev, data)}
            line = _canonical(row) + "\n"
            with open(self.path, "ab") as f:
                f.write(line.encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
        return event


_FIELDS = [f.name for f in fields(Event)]


def read_events(path: Path) -> list[Event]:
    events = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                events.append(Event(**{k: row[k] for k in _FIELDS}))
    return events


def verify_chain(path: Path) -> bool:
    path = Path(path)
    if not path.exists():
        return False
    prev = GENESIS
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                row = json.loads(line)
                if row.pop("prev") != prev:
                    return False
                claimed = row.pop("hash")
                if set(row) != set(_FIELDS) or claimed != _hash(prev, row):
                    return False
                prev = claimed
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeDecodeError):
        return False
    return True
