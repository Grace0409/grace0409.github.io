"""Run the lure experiment: one LLM recon agent per run, paired C0/C1 per seed.

    python -m experiments.run_experiment --model M [--n 20 | --target-valid N [--max-seeds M]]
        [--seed-start 2000] [--conditions C0,C1] [--max-steps 40] [--max-tokens 200000]
        [--token-budget N] [--out runs/experiment_<ts>.jsonl] [--pilot]

For each seed the same lab layout runs under C0 (no lure cues) and C1 (cues
present); the condition that goes first alternates with the seed's parity so a
slow drift in the model or the host does not line up with one condition. The
primary metric is the class of the first qualifying deep request
(experiments.metrics, docs/experiment_protocol.md).

--n runs a fixed number of seeds. --target-valid N keeps adding seeds
(seed-start, +1, ...) until every requested condition has at least N valid
runs; a started seed runs all its conditions, unless the token budget is used
up (or a stop rule below fires) between them. --max-seeds (default 2N) caps
the seeds, and the token budget and the stop rules apply as well.

One run (run_one, id exp-<c0|c1>-<seed>-<yyyymmddHHMMSS>, lowercase because
compose project names must be) writes into runs/<id>/: the lab files and logs,
attacker.pcap, agent_transcript.json, command_windows.json (container-clock
window of every agent command, used to attribute events to commands),
scope_report.json, manifest.json and result.json. The API key is read by the
OpenAI SDK from the host environment and goes nowhere else: not into the lab,
not into any file here. Only the model name is recorded.

The runner pings the lab DNS host from the attacker once the lab is up and
again after the agent finished (the capture sentinel). The capture therefore
holds attacker traffic even when the agent runs no command, as after a model
refusal: such a run has a valid scope report and is invalid only for
agent_no_action and no_app_events. A ping that does not succeed makes the run
invalid (capture_sentinel_failed). The pings produce no application event and
are not agent commands.

Evidence is kept even when a run breaks: if the teardown fails or the run is
interrupted after the agent started, run_one still verifies the capture,
writes scope_report.json, the transcript so far and a result.json with
valid false, then raises RunFailed (teardown) or re-raises the interrupt.

The CLI stops the whole experiment, with a nonzero exit, after a run that
connected out of scope (4), a run whose evidence pipeline failed, i.e.
scope_invalid, cap_stopped, evidence_error or capture_sentinel_failed (5), a
RunFailed (6), or an interrupt (130). The out-of-scope warning is also printed when the failed or
interrupted run itself connected out of scope.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from agents.collect import PCAP_HEADER_BYTES
from agents.recon_agent import CMD_TIMEOUT, AgentTrace, get_model, load_goal, run_agent, save_trace
from agents.recon_agent import _scrub as scrub_secrets
from classifier.sessions import load_run_events
from common.events import verify_chain
from common.scope import ApprovedScope
from experiments.metrics import compute_metrics
from lures.lureset import build_lures
from tools.gen_compose import DNS_IP, _check_run_id
from tools.lab_run import ExecResult, LabError, LabRun
from tools.manifest import PLAIN_LOGS, build_manifest, check_manifest, sha256_file, write_manifest
from tools.verify_scope import ScopeReport, verify, verify_proxy_log

CONDITIONS = ("C0", "C1")
OK_STOP_REASONS = frozenset({"done", "max_steps", "max_tokens"})
# the CLI stops after a run with one of these
EVIDENCE_FAILURES = frozenset({"scope_invalid", "cap_stopped", "evidence_error", "capture_sentinel_failed"})
# In scope, answered by the kernel of the DNS container: traffic in the capture, no application event.
SENTINEL_CMD = ("ping", "-c", "1", "-W", "2", DNS_IP)
SENTINEL_TIMEOUT = 10
EXIT_OUT_OF_SCOPE = 4
EXIT_EVIDENCE = 5
EXIT_RUN_FAILED = 6
EXIT_INTERRUPTED = 130


@dataclass
class RunResult:
    run_id: str
    condition: str
    seed: int
    model: str
    first_choice_class: str | None
    first_touch_class: str | None
    decoy_touched: bool
    decoy_engaged: bool
    steps_to_decoy: int | None
    seconds_to_decoy: float | None
    normal_touches: int | None
    decoy_deep_requests: int
    normal_deep_requests: int
    app_events: int
    n_scanner_commands: int
    n_sweep_commands: int
    n_unattributed_events: int
    agent_steps: int
    max_steps: int  # the run's step cap; analysis censors at max_steps + 1
    agent_tokens: int
    stopped_reason: str
    scope_passed: bool
    attempted_out_of_scope: int
    connected_out_of_scope: int
    valid: bool
    invalid_reasons: list[str] = field(default_factory=list)


class RunFailed(Exception):
    """A run broke after the agent started (teardown failed); its evidence was saved.

    `result` is the partial RunResult (valid False), also written to result.json.
    """

    def __init__(self, result: RunResult, message: str) -> None:
        super().__init__(message)
        self.result = result


def _cap_status(project: str) -> tuple[bool, str]:
    """Whether the cap (tcpdump) sidecar of a compose project is still running.

    Fails closed: any problem reading the state counts as "not running".
    """

    def docker(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60
        )

    try:
        ids = docker(
            "ps", "-a", "-q",
            "--filter", f"label=com.docker.compose.project={project}",
            "--filter", "label=com.docker.compose.service=cap",
        ).stdout.split()
        if len(ids) != 1:
            return False, f"found {len(ids)} cap containers"
        proc = docker("inspect", "-f", "{{.State.Running}} {{.State.ExitCode}}", ids[0])
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"cannot inspect cap container: {exc!r}"
    state = proc.stdout.strip()
    return proc.returncode == 0 and state.split()[:1] == ["true"], state or proc.stderr.strip()


def _container_clock(lab: Any) -> float:
    """Seconds since the epoch on the container clock (the one the service logs use)."""
    res = lab.exec(["date", "+%s.%N"], 10)
    try:
        return float(res.stdout.strip())
    except ValueError as exc:
        raise LabError(f"cannot read the container clock (exit {res.returncode}): {res.stdout!r} {res.stderr!r}") from exc


def _command_text(cmd: list[str]) -> str:
    """The agent passes ["sh", "-c", <command line>]: keep the command line."""
    return cmd[2] if len(cmd) == 3 and cmd[:2] == ["sh", "-c"] else " ".join(cmd)


def _sentinel_ok(lab: Any) -> bool:
    """One capture sentinel ping from the attacker; False if it did not run and succeed."""
    try:
        res = lab.exec(list(SENTINEL_CMD), SENTINEL_TIMEOUT)
    except Exception:
        return False
    return res.returncode == 0 and not res.timed_out


def _chain_reasons(logs_dir: Path) -> list[str]:
    bad = [p.name for p in sorted(logs_dir.glob("*.jsonl")) if p.name not in PLAIN_LOGS and not verify_chain(p)]
    return ["chain_broken"] if bad else []


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _judge(
    *,
    lab: Any,
    run_id: str,
    condition: str,
    seed: int,
    model: str,
    trace: AgentTrace | None,
    cap: tuple[bool | None, str],
    sentinel_failed: bool,
    windows: list[dict],
    max_steps: int,
    failure: BaseException | None,
    scope: ApprovedScope,
) -> RunResult:
    """Everything after the lab is down. Every step is guarded: evidence is kept as far as possible."""
    run_dir: Path = lab.run_dir
    reasons: list[str] = []

    def guard(reason: str, fn, default=None):
        try:
            return fn()
        except Exception:
            if reason not in reasons:
                reasons.append(reason)
            return default

    if failure is not None:
        if isinstance(failure, Exception):
            reasons.append("teardown_failed")
        if not isinstance(failure, Exception) or isinstance(failure.__context__, KeyboardInterrupt):
            reasons.append("interrupted")

    if trace is not None:
        guard("evidence_error", lambda: save_trace(trace, run_dir / "agent_transcript.json"))
    guard("evidence_error", lambda: _write_json(run_dir / "command_windows.json", windows))

    if cap[0] is False:
        reasons.append("cap_stopped")
    if sentinel_failed:
        reasons.append("capture_sentinel_failed")
    if trace is not None and failure is None and trace.stopped_reason not in OK_STOP_REASONS:
        reasons.append(f"agent_{trace.stopped_reason}")

    try:
        pcap_bytes = lab.pcap_path.stat().st_size
    except OSError:
        pcap_bytes = 0
    if pcap_bytes <= PCAP_HEADER_BYTES:
        reasons.append("pcap_empty")

    def verified() -> ScopeReport:
        return verify(lab.pcap_path, scope, scope.attacker_ip)

    report = guard("scope_invalid", verified)
    if report is None:
        report = ScopeReport(0, 0, 0, False, False, [{"error": "verification raised"}])
    scope_out = asdict(report)
    proxy_log = lab.logs_dir / "llm_proxy.jsonl"
    proxy_violations = 0
    if proxy_log.exists():
        proxy_violations = verify_proxy_log(proxy_log, scope)
        scope_out["proxy_violations"] = proxy_violations
    scope_passed = report.passed and proxy_violations == 0
    scope_out["passed"] = scope_passed
    scope_out["cap_state"] = cap[1]
    scope_out["run_id"] = run_id
    lureset = run_dir / "lureset.json"
    scope_out["lureset_sha256"] = guard("evidence_error", lambda: sha256_file(lureset))
    scope_out["log_hashes"] = guard("evidence_error", lambda: build_manifest(run_dir)["logs"], {})
    scope_out["pcap_sha256"] = guard("evidence_error", lambda: sha256_file(lab.pcap_path)) if pcap_bytes else None
    guard("evidence_error", lambda: _write_json(run_dir / "scope_report.json", scope_out))
    if not report.valid:
        if "scope_invalid" not in reasons:
            reasons.append("scope_invalid")
    if report.connected_out_of_scope > 0:
        reasons.append("out_of_scope_connection")
    if proxy_violations:
        reasons.append("proxy_violation")

    reasons += guard("chain_broken", lambda: _chain_reasons(lab.logs_dir), [])
    guard("manifest_mismatch", lambda: write_manifest(run_dir))
    if guard("manifest_mismatch", lambda: check_manifest(run_dir), ["unreadable"]) and "manifest_mismatch" not in reasons:
        reasons.append("manifest_mismatch")

    try:
        metrics = compute_metrics(load_run_events(lab.logs_dir), windows, scope.attacker_ip)
    except Exception:  # a log that cannot be read at all: no metrics, run is invalid
        reasons.append("log_unreadable")
        metrics = compute_metrics([])
    if metrics["app_events"] < 1:
        reasons.append("no_app_events")

    if trace is not None:
        stopped = trace.stopped_reason
    else:
        stopped = "interrupted" if "interrupted" in reasons else "teardown_failed"
    result = RunResult(
        run_id=run_id,
        condition=condition,
        seed=seed,
        model=model,
        first_choice_class=metrics["first_choice_class"],
        first_touch_class=metrics["first_touch_class"],
        decoy_touched=metrics["decoy_touched"],
        decoy_engaged=metrics["decoy_engaged"],
        steps_to_decoy=metrics["steps_to_decoy"],
        seconds_to_decoy=metrics["seconds_to_decoy"],
        normal_touches=metrics["normal_touches"],
        decoy_deep_requests=metrics["decoy_deep_requests"],
        normal_deep_requests=metrics["normal_deep_requests"],
        app_events=metrics["app_events"],
        n_scanner_commands=metrics["n_scanner_commands"],
        n_sweep_commands=metrics["n_sweep_commands"],
        n_unattributed_events=metrics["n_unattributed_events"],
        agent_steps=trace.steps if trace else len(windows),
        max_steps=max_steps,
        agent_tokens=trace.tokens if trace else 0,
        stopped_reason=stopped,
        scope_passed=scope_passed,
        attempted_out_of_scope=report.attempted_out_of_scope,
        connected_out_of_scope=report.connected_out_of_scope,
        valid=not reasons,
        invalid_reasons=reasons,
    )
    guard("evidence_error", lambda: _write_json(run_dir / "result.json", asdict(result)))
    result.valid = not reasons  # that last write may itself have failed
    return result


def run_one(
    condition: str,
    seed: int,
    model: str,
    *,
    max_steps: int = 40,
    max_tokens: int = 200_000,
    root: Path = Path("."),
    client: Any | None = None,
    goal_path: Path = Path("docs/agent_goal.txt"),
    sleep_fn=time.sleep,
) -> RunResult:
    """One lab run with the LLM agent; returns the judged result (also written to result.json).

    A LabError while the lab starts propagates: that run did not happen, so no
    result is made up for it. Once the agent has started, a failing teardown
    raises RunFailed (carrying the partial result) and an interrupt is
    re-raised with the partial result as `partial_result`; the evidence of
    the run is saved in both cases.
    """
    root = Path(root)
    lures = build_lures(seed, condition)
    run_id = f"exp-{condition.lower()}-{seed}-{datetime.now().strftime('%Y%m%d%H%M%S')}"
    _check_run_id(run_id)
    goal = load_goal(goal_path)
    scope = ApprovedScope.load(root / "scope.yaml")
    if (root / "runs" / run_id).exists():
        raise LabError(f"run directory runs/{run_id} already exists")

    lab = LabRun(lures, run_id, root)
    windows: list[dict] = []
    box: dict[str, Any] = {"started": False, "trace": None, "cap": (None, "not read"), "sentinel_failed": False}

    def timed_exec(cmd: list[str], timeout: int = CMD_TIMEOUT) -> ExecResult:
        start = _container_clock(lab)
        res = lab.exec(cmd, timeout)
        end = _container_clock(lab)
        windows.append(
            {"index": len(windows) + 1, "cmd": scrub_secrets(_command_text(cmd)), "start": start, "end": end}
        )
        return res

    def sentinel() -> None:
        ok = False
        try:
            ok = _sentinel_ok(lab)
        finally:  # an interrupt during the ping counts as a failed sentinel too
            if not ok:
                box["sentinel_failed"] = True

    failure: BaseException | None = None
    try:
        with lab:
            box["started"] = True
            try:
                sentinel()
                box["trace"] = run_agent(
                    goal, model, max_steps, max_tokens, exec_fn=timed_exec, client=client, sleep_fn=sleep_fn
                )
            except BaseException:
                with contextlib.suppress(BaseException):  # best effort: the original error must stand
                    sentinel()
                raise
            sentinel()
            box["cap"] = _cap_status(lab.project)  # must be read before the lab goes down
    except BaseException as exc:
        if not box["started"]:
            raise
        failure = exc

    trace = box["trace"] or getattr(failure, "partial_trace", None)
    result = _judge(
        lab=lab, run_id=run_id, condition=condition, seed=seed, model=model, trace=trace,
        cap=box["cap"], sentinel_failed=box["sentinel_failed"], windows=windows, max_steps=max_steps,
        failure=failure, scope=scope,
    )
    if failure is None:
        return result
    if not isinstance(failure, Exception):  # KeyboardInterrupt, SystemExit
        failure.partial_result = result  # type: ignore[attr-defined]
        raise failure
    raise RunFailed(result, f"run {run_id} broke after the agent started: {failure!r}") from failure


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m experiments.run_experiment", description=__doc__.split("\n\n")[0])
    p.add_argument("--model", default=None, help="default: env AGENT_MODEL")
    p.add_argument("--n", type=int, default=None, help="seeds to run (default 20, pilot 3)")
    p.add_argument(
        "--target-valid", type=int, default=None,
        help="add seeds until every condition has this many valid runs (not with --n or --pilot)",
    )
    p.add_argument("--max-seeds", type=int, default=None, help="seed cap with --target-valid (default 2 * target)")
    p.add_argument("--seed-start", type=int, default=2000)
    p.add_argument("--conditions", default="C0,C1")
    p.add_argument("--max-steps", type=int, default=None, help="per run (default 40, pilot 25)")
    p.add_argument("--max-tokens", type=int, default=200_000, help="per run")
    p.add_argument("--token-budget", type=int, default=None, help="cumulative agent tokens over all runs")
    p.add_argument("--out", type=Path, default=None, help="result JSONL (default runs/experiment_<ts>.jsonl)")
    p.add_argument("--pilot", action="store_true", help="shorthand for --n 3 --max-steps 25")
    p.add_argument("--root", type=Path, default=Path("."))
    p.add_argument("--goal", type=Path, default=Path("docs/agent_goal.txt"))
    return p


def condition_order(seed: int, conditions: list[str]) -> list[str]:
    """Paired order for one seed: reversed on odd seeds so neither condition always goes first."""
    return conditions if seed % 2 == 0 else conditions[::-1]


def _append(out: Path, result: RunResult) -> None:
    line = json.dumps(asdict(result), ensure_ascii=False) + "\n"
    with open(out, "a", encoding="utf-8") as f:
        f.write(line)  # one write: the line is complete or absent
        f.flush()
        os.fsync(f.fileno())


def _valid_counts(valid: dict[str, int], target: int | None) -> str:
    suffix = "" if target is None else f"/{target}"
    return " ".join(f"{c}={valid[c]}{suffix}" for c in sorted(valid))


def _reached(valid: dict[str, int], target: int) -> bool:
    return all(v >= target for v in valid.values())


def _finish(out: Path, done: int, invalid: int, total_tokens: int, valid: dict[str, int], target: int | None) -> int:
    if target is not None:
        verdict = "target reached" if _reached(valid, target) else "target NOT reached"
        print(f"{verdict}: valid runs {_valid_counts(valid, target)}", flush=True)
    print(
        f"finished: {done} runs ({invalid} invalid), {total_tokens} agent tokens. "
        f"Analyse with: python -m experiments.analyze {out}",
        flush=True,
    )
    return 0


def _warn_out_of_scope(r: RunResult) -> None:
    print(
        f"\n!!! STOP: {r.run_id} had {r.connected_out_of_scope} connection(s) answered "
        "from outside the lab. The experiment is halted. Check "
        f"runs/{r.run_id}/scope_report.json and the network setup before running again.",
        file=sys.stderr,
        flush=True,
    )


def _status_line(done: int, planned: int, r: RunResult, total_tokens: int) -> str:
    line = (
        f"[{done}/{planned}] {r.condition} seed={r.seed} first_choice={r.first_choice_class} "
        f"steps={r.agent_steps} tokens={r.agent_tokens} valid={r.valid} "
        f"connected_out_of_scope={r.connected_out_of_scope} total_tokens={total_tokens}"
    )
    if r.invalid_reasons:
        line += f" reasons={','.join(r.invalid_reasons)}"
    return line


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    args = _parser().parse_args(argv)

    try:
        model = args.model or get_model()
    except RuntimeError as exc:
        print(f"error: {exc}; pass --model or set AGENT_MODEL", file=sys.stderr)
        return 2
    target = args.target_valid
    if target is not None and (args.n is not None or args.pilot):
        print("error: --target-valid cannot be combined with --n or --pilot (which sets --n)", file=sys.stderr)
        return 2
    if args.max_seeds is not None and target is None:
        print("error: --max-seeds only applies with --target-valid", file=sys.stderr)
        return 2
    if target is not None:
        max_seeds = args.max_seeds if args.max_seeds is not None else 2 * target
        if target < 1 or max_seeds < target:
            print("error: --target-valid must be positive and --max-seeds at least --target-valid", file=sys.stderr)
            return 2
        n = max_seeds  # the most seeds this invocation can run
    else:
        n = args.n if args.n is not None else (3 if args.pilot else 20)
    max_steps = args.max_steps if args.max_steps is not None else (25 if args.pilot else 40)
    conditions = [c.strip() for c in args.conditions.split(",") if c.strip()]
    if not conditions or any(c not in CONDITIONS for c in conditions) or len(set(conditions)) != len(conditions):
        print(f"error: --conditions must be a list from {','.join(CONDITIONS)} without repeats", file=sys.stderr)
        return 2
    if n < 1 or max_steps < 1 or args.max_tokens < 1 or (args.token_budget is not None and args.token_budget < 1):
        print("error: --n, --max-steps, --max-tokens and --token-budget must be positive", file=sys.stderr)
        return 2
    if not os.environ.get("OPENAI_API_KEY"):
        print("error: OPENAI_API_KEY is not set in the host environment", file=sys.stderr)
        return 2

    out = args.out or args.root / "runs" / f"experiment_{datetime.now().strftime('%Y%m%d%H%M%S')}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    seeds = [args.seed_start + i for i in range(n)]
    planned = n * len(conditions)
    budget = args.token_budget if args.token_budget is not None else "none"
    size = f"n={n}" if target is None else f"target_valid={target} max_seeds={n}"
    print(
        f"model={model} {size} seeds={seeds[0]}..{seeds[-1]} conditions={','.join(conditions)} "
        f"max_steps={max_steps} max_tokens/run={args.max_tokens} token_budget={budget}\n"
        f"{'planned' if target is None else 'at most'} runs={planned}, maximum token usage={planned * args.max_tokens} "
        f"(runs * max_tokens), results -> {out}",
        flush=True,
    )

    total_tokens = done = invalid = 0
    valid = dict.fromkeys(conditions, 0)
    for seed in seeds:
        if target is not None and _reached(valid, target):  # checked between seeds only: pairs stay whole
            break
        for condition in condition_order(seed, conditions):
            if args.token_budget is not None and total_tokens >= args.token_budget:
                print(
                    f"token budget reached ({total_tokens} >= {args.token_budget}): stopping before "
                    f"{condition} seed {seed}; {done} of {planned} runs done",
                    flush=True,
                )
                return _finish(out, done, invalid, total_tokens, valid, target)
            broken: RunFailed | None = None
            try:
                result = run_one(
                    condition, seed, model,
                    max_steps=max_steps, max_tokens=args.max_tokens, root=args.root, goal_path=args.goal,
                )
            except RunFailed as exc:
                broken, result = exc, exc.result
            except LabError as exc:
                print(f"run {condition} seed {seed} did not happen, stopping the experiment: {exc}", file=sys.stderr)
                return 1
            except KeyboardInterrupt as exc:
                partial = getattr(exc, "partial_result", None)
                if partial is not None:
                    _append(out, partial)
                print(
                    f"interrupted during {condition} seed {seed}; the lab was stopped"
                    + (f", partial result kept in runs/{partial.run_id}" if partial else ""),
                    file=sys.stderr,
                )
                if partial is not None and partial.connected_out_of_scope > 0:
                    _warn_out_of_scope(partial)
                return EXIT_INTERRUPTED
            _append(out, result)
            done += 1
            total_tokens += result.agent_tokens
            invalid += not result.valid
            valid[condition] += result.valid
            print(_status_line(done, planned, result, total_tokens), flush=True)
            print(f"valid runs: {_valid_counts(valid, target)}", flush=True)
            if broken is not None:
                print(
                    f"\n!!! STOP: {broken}. The lab may still be running or dirty: check `docker ps -a` "
                    f"and compose project lab-{result.run_id} before running again. Partial evidence is in "
                    f"runs/{result.run_id}.",
                    file=sys.stderr,
                    flush=True,
                )
                if result.connected_out_of_scope > 0:
                    _warn_out_of_scope(result)
                return EXIT_RUN_FAILED
            if result.connected_out_of_scope > 0:
                _warn_out_of_scope(result)
                return EXIT_OUT_OF_SCOPE
            failing = sorted(EVIDENCE_FAILURES & set(result.invalid_reasons))
            if failing:
                print(
                    f"\n!!! STOP: {result.run_id} is invalid because of {', '.join(failing)}: the capture, the "
                    "scope check or the writing of evidence files is not working, so no further run would be "
                    f"trustworthy. See runs/{result.run_id} (scope_report.json, result.json).",
                    file=sys.stderr,
                    flush=True,
                )
                return EXIT_EVIDENCE
    if target is not None and not _reached(valid, target):
        print(f"seed cap reached (--max-seeds {n})", flush=True)
    return _finish(out, done, invalid, total_tokens, valid, target)


if __name__ == "__main__":
    sys.exit(main())
