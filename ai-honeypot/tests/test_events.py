import json
import threading
from pathlib import Path

import pytest

from common.events import Event, EventLog, read_events, verify_chain

KW = dict(
    src="10.0.0.5",
    dst="10.0.0.10",
    dst_port=22,
    asset_id="web-01",
    asset_class="decoy",
    proto="tcp",
    event_type="connect",
)


def make_log(tmp_path: Path) -> tuple[EventLog, Path]:
    path = tmp_path / "events.jsonl"
    return EventLog(path, run_id="run-1"), path


def test_emit_then_read_roundtrip(tmp_path):
    log, path = make_log(tmp_path)
    e1 = log.emit(**KW)
    e2 = log.emit(**{**KW, "event_type": "login", "detail": {"user": "root", "한글": "값"}})
    events = read_events(path)
    assert events == [e1, e2]
    assert events[0].run_id == "run-1"
    assert events[0].detail == {}
    assert events[1].detail == {"user": "root", "한글": "값"}
    assert isinstance(events[0].ts, float)


def test_chain_valid_after_emit(tmp_path):
    log, path = make_log(tmp_path)
    for i in range(3):
        log.emit(**{**KW, "detail": {"i": i}})
    assert verify_chain(path) is True
    first = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert first["prev"] == "0" * 64


def test_chain_detects_tamper(tmp_path):
    log, path = make_log(tmp_path)
    for i in range(3):
        log.emit(**{**KW, "detail": {"i": i}})
    lines = path.read_text(encoding="utf-8").splitlines()
    row = json.loads(lines[1])
    row["detail"] = {"i": 99}
    lines[1] = json.dumps(row, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert verify_chain(path) is False


def test_chain_detects_deleted_line(tmp_path):
    log, path = make_log(tmp_path)
    for i in range(3):
        log.emit(**{**KW, "detail": {"i": i}})
    lines = path.read_text(encoding="utf-8").splitlines()
    del lines[1]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert verify_chain(path) is False


def test_chain_false_on_invalid_json_and_missing_file(tmp_path):
    log, path = make_log(tmp_path)
    log.emit(**KW)
    with path.open("a", encoding="utf-8") as f:
        f.write("not json\n")
    assert verify_chain(path) is False
    assert verify_chain(tmp_path / "missing.jsonl") is False


def test_invalid_asset_class_rejected(tmp_path):
    log, path = make_log(tmp_path)
    with pytest.raises(ValueError):
        log.emit(**{**KW, "asset_class": "honeypot"})
    with pytest.raises(ValueError):
        Event(ts=1.0, run_id="r", src="a", dst="b", dst_port=1, asset_id="x",
              asset_class="bogus", proto="tcp", event_type="t")
    assert not path.exists() or path.read_text(encoding="utf-8") == ""


def test_concurrent_emit_keeps_chain_valid(tmp_path):
    path = tmp_path / "events.jsonl"
    # separate EventLog instances on the same file, as separate services would do
    logs = [EventLog(path, run_id="run-1") for _ in range(4)]

    def work(log):
        for i in range(25):
            log.emit(**{**KW, "detail": {"i": i}})

    threads = [threading.Thread(target=work, args=(lg,)) for lg in logs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(read_events(path)) == 100
    assert verify_chain(path) is True


def _assert_ts_monotonic(path: Path, expected: int) -> None:
    events = read_events(path)
    assert len(events) == expected
    ts = [e.ts for e in events]
    assert ts == sorted(ts)
    assert verify_chain(path) is True


def test_ts_non_decreasing_in_file_order_threads(tmp_path):
    path = tmp_path / "events.jsonl"
    logs = [EventLog(path, run_id="run-1") for _ in range(8)]

    def work(log):
        for _ in range(40):
            log.emit(**KW)

    threads = [threading.Thread(target=work, args=(lg,)) for lg in logs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    _assert_ts_monotonic(path, 320)


def _mp_worker(path: str) -> None:
    log = EventLog(Path(path), run_id="run-1")
    for _ in range(40):
        log.emit(**KW)


def test_ts_non_decreasing_in_file_order_processes(tmp_path):
    import multiprocessing

    path = tmp_path / "events.jsonl"
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_mp_worker, args=(str(path),)) for _ in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
        assert p.exitcode == 0
    _assert_ts_monotonic(path, 160)


def test_ts_clamped_to_previous_line_ts(tmp_path, monkeypatch):
    log, path = make_log(tmp_path)
    monkeypatch.setattr("common.events.time.time", lambda: 1000.0)
    e1 = log.emit(**KW)
    monkeypatch.setattr("common.events.time.time", lambda: 999.0)
    e2 = log.emit(**KW)
    assert e1.ts == 1000.0
    assert e2.ts == 1000.0
    assert verify_chain(path) is True


@pytest.mark.parametrize("tail", ['{"ts": 1.0, "run_id": "r', "not json\n"])
def test_torn_tail_makes_emit_raise_and_verify_false(tmp_path, tail):
    log, path = make_log(tmp_path)
    log.emit(**KW)
    with path.open("ab") as f:
        f.write(tail.encode("utf-8"))
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="log corrupt"):
        log.emit(**KW)
    assert path.read_bytes() == before  # no silent repair
    assert verify_chain(path) is False
