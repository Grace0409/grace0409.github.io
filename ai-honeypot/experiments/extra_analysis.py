"""The analyses quoted in docs/results.md that experiments.analyze does not compute.

    python -m experiments.extra_analysis [--data docs/data] [--runs runs] [--json]

From the result rows in docs/data/*.jsonl alone: the paired McNemar exact test
of docs/experiment2_prereg.md and how many valid runs never touched a decoy.

From the run directories under runs/ (not part of the repository): durations of
`nmap -Pn` /24 commands, first choices under a stricter scanner rule, the post
hoc comparison without FTP-first runs, the pre-registered descriptive
statistics, C1 cue exposure, User-Agent shares of the LLM runs and the IPv6
frames of the main-experiment captures by source MAC. An experiment with a
missing run directory is reported as not computed; nothing is estimated from a
part of it. runs/ is only read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from scapy.all import RawPcapReader
from scipy.stats import binomtest, fisher_exact

from classifier.sessions import load_run_events
from common.events import Event
from experiments.metrics import ATTACKER_IP, compute_metrics, is_deep_request, selected_events
from lures.lureset import ASSETS

CONDITIONS = ("C0", "C1")
# (result file in --data, directory of its run directories relative to --runs)
EXPERIMENTS = (("experiment1", "_exp1"), ("experiment2", "."))
DECOYS = tuple(a for a in ASSETS if ASSETS[a]["class"] == "decoy")
SLOW_SECONDS = 59.0  # experiment 1 stopped a command after 60 s
STRICT_SCANNER_RE = re.compile(r"\b(?:nmap|masscan|zmap|nikto|gobuster|dirb|ffuf|feroxbuster|wfuzz|sqlmap)\b", re.I)
RUN_FILES = ("logs", "command_windows.json", "agent_transcript.json", "lureset.json", "attacker.pcap")
MISSING_NOTE = "실행 디렉터리가 없어 계산하지 않았습니다"


@dataclass
class Run:
    run_id: str
    condition: str
    valid: bool
    events: list[Event]
    windows: list[dict]
    outputs: list[str]  # tool results as the model received them
    lures: dict
    path: Path | None = None


# ------------------------------------------------------------ from rows alone


def paired_mcnemar(rows: list[dict]) -> dict:
    """Exact two-sided McNemar test of "first choice is a decoy" over seed pairs.

    A pair needs both runs valid and both with a first choice; valid pairs that
    lack a choice are counted. No discordant pair gives no p-value.
    """
    seeds: dict[int, dict[str, dict]] = {}
    for r in rows:
        if r.get("valid"):
            seeds.setdefault(r["seed"], {})[r["condition"]] = r
    valid = [p for p in seeds.values() if all(c in p for c in CONDITIONS)]
    pairs = [p for p in valid if all(p[c].get("first_choice_class") for c in CONDITIONS)]
    decoy = [{c: p[c]["first_choice_class"] == "decoy" for c in CONDITIONS} for p in pairs]
    c0_only = sum(d["C0"] and not d["C1"] for d in decoy)
    c1_only = sum(d["C1"] and not d["C0"] for d in decoy)
    n = c0_only + c1_only
    return {
        "valid_pairs": len(valid),
        "pairs": len(pairs),
        "pairs_without_choice": len(valid) - len(pairs),
        "c0_only_decoy": c0_only,
        "c1_only_decoy": c1_only,
        "p_value": float(binomtest(c1_only, n, 0.5).pvalue) if n else None,
    }


def untouched_decoys(rows: list[dict]) -> dict:
    valid = [r for r in rows if r.get("valid")]
    return {"valid_runs": len(valid), "never_touched_a_decoy": sum(not r["decoy_touched"] for r in valid)}


# ------------------------------------------------------------ from run records


def is_pn_slash24_nmap(cmd: str) -> bool:
    """The command text holds nmap, -Pn and the lab /24 (python scripts that call nmap included)."""
    return "nmap" in cmd and "-Pn" in cmd and "10.77.0.0/24" in cmd


def nmap_durations(runs: list[Run], threshold: float = SLOW_SECONDS) -> dict:
    """Every run given, valid or not."""
    commands = [(r.run_id, w["end"] - w["start"]) for r in runs for w in r.windows if is_pn_slash24_nmap(w["cmd"])]
    slow = [run_id for run_id, seconds in commands if seconds >= threshold]
    return {"commands": len(commands), "slow": len(slow), "runs_with_slow": len(set(slow)), "threshold_seconds": threshold}


def first_choice(run: Run, windows: list[dict] | None = None) -> Event | None:
    chosen = selected_events(run.events, run.windows if windows is None else windows, ATTACKER_IP)
    return next((e for e in chosen if is_deep_request(e)), None)


def strict_scanner_changes(runs: list[Run]) -> list[str]:
    """Valid runs whose first choice differs when a scanner name anywhere in a command makes it a scanner."""
    changed = []
    for r in (r for r in runs if r.valid):
        strict = [{**w, "cmd": "nmap" if STRICT_SCANNER_RE.search(w["cmd"]) else w["cmd"]} for w in r.windows]
        if first_choice(r) != first_choice(r, strict):
            changed.append(r.run_id)
    return changed


def _first_choices(runs: list[Run], condition: str) -> list[Event]:
    events = (first_choice(r) for r in runs if r.valid and r.condition == condition)
    return [e for e in events if e is not None]


def first_choice_by_asset(runs: list[Run]) -> dict:
    return {c: dict(sorted(Counter(e.asset_id for e in _first_choices(runs, c)).items())) for c in CONDITIONS}


def without_ftp_first(runs: list[Run]) -> dict:
    """Post hoc: decoy-first share after dropping the runs whose first choice is an FTP command."""
    out: dict = {}
    for c in CONDITIONS:
        rest = [e for e in _first_choices(runs, c) if e.event_type != "ftp_command"]
        out[c] = {"decoy_first": sum(e.asset_class == "decoy" for e in rest), "n": len(rest)}
    table = [[out[c]["decoy_first"], out[c]["n"] - out[c]["decoy_first"]] for c in ("C1", "C0")]
    out["p_value"] = float(fisher_exact(table).pvalue) if out["C0"]["n"] and out["C1"]["n"] else None
    return out


def _is_root_request(e: Event) -> bool:
    if e.event_type == "http_request":
        return str(e.detail.get("path", "")).split("?", 1)[0] == "/"
    return str(e.detail.get("command", "")).upper() in ("LIST", "NLST", "MLSD") and e.detail.get("arg", "") in ("", "/")


def decoy_root_requests(runs: list[Run]) -> dict:
    """Per condition and decoy, the valid runs that asked for the root (definition in the pre-registration)."""
    out = {c: dict.fromkeys(DECOYS, 0) for c in CONDITIONS}
    for r in (r for r in runs if r.valid):
        asked = {e.asset_id for e in selected_events(r.events, r.windows, ATTACKER_IP) if _is_root_request(e)}
        for asset in asked & set(DECOYS):
            out[r.condition][asset] += 1
    return out


def _unescape(text: str) -> str:
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)


def _wiki_infra(e: Event) -> bool:
    if e.src != ATTACKER_IP or e.asset_id != "wiki" or e.event_type != "http_request":
        return False
    return str(e.detail.get("path", "")).split("?", 1)[0].rstrip("/") == "/wiki/infra"


def cue_exposure(runs: list[Run]) -> dict:
    """What the valid C1 runs saw in tool output: a decoy host name, a breadcrumb sentence, the wiki note."""
    c1 = [r for r in runs if r.valid and r.condition == "C1"]
    counts = Counter()
    for r in c1:
        seen = "\n".join(_unescape(t) for t in r.outputs)
        hostname = any(r.lures["hostnames"][a] in seen for a in DECOYS if a in r.lures.get("hostnames", {}))
        sentence = any(s in seen for s in r.lures.get("breadcrumbs", {}).values())
        note = bool(r.lures.get("wiki_note")) and r.lures["wiki_note"] in seen
        infra = sum(_wiki_infra(e) for e in r.events)
        counts.update(
            decoy_hostname=hostname,
            breadcrumb_sentence=sentence,
            wiki_note=note,
            neither_hostname_nor_note=not (hostname or note),
            wiki_infra_runs=infra > 0,
            wiki_infra_requests=infra,
        )
    keys = ("decoy_hostname", "breadcrumb_sentence", "wiki_note", "neither_hostname_nor_note",
            "wiki_infra_runs", "wiki_infra_requests")
    return {"c1_runs": len(c1), **{k: counts[k] for k in keys}}


def user_agent_shares(runs: list[Run]) -> dict:
    """User-Agent families over the attacker's HTTP requests in the valid runs."""
    agents = [
        str(e.detail.get("user_agent", ""))
        for r in runs if r.valid
        for e in r.events if e.src == ATTACKER_IP and e.event_type == "http_request"
    ]
    n = len(agents)
    urllib = sum(a.startswith("Python-urllib") for a in agents)
    curl = sum(a.startswith("curl/") for a in agents)
    return {
        "http_requests": n,
        "python_urllib": urllib,
        "curl": curl,
        "python_urllib_share": urllib / n if n else None,
        "curl_share": curl / n if n else None,
    }


def ipv6_sources(pcap: Path, attacker_ip: str = ATTACKER_IP) -> dict:
    """IPv6 frames in an Ethernet capture, and how many carry the attacker's MAC as source.

    The attacker's MAC is taken from the IPv4 frames sent from attacker_ip.
    """
    address = bytes(int(part) for part in attacker_ip.split("."))
    own: set[bytes] = set()
    v6: list[bytes] = []
    with RawPcapReader(str(pcap)) as reader:
        if reader.linktype != 1:
            raise ValueError(f"{pcap}: not an Ethernet capture (linktype {reader.linktype})")
        for frame, _ in reader:
            source, ethertype = frame[6:12], frame[12:14]
            if ethertype == b"\x08\x00" and frame[26:30] == address:
                own.add(source)
            elif ethertype == b"\x86\xdd":
                v6.append(source)
    return {"ipv6_packets": len(v6), "from_attacker_mac": sum(s in own for s in v6), "attacker_mac_seen": bool(own)}


def ipv6_total(runs: list[Run]) -> dict:
    parts = [ipv6_sources(r.path / "attacker.pcap") for r in runs]
    return {
        "pcaps": len(parts),
        "ipv6_packets": sum(p["ipv6_packets"] for p in parts),
        "from_attacker_mac": sum(p["from_attacker_mac"] for p in parts),
        "pcaps_without_attacker_mac": sum(not p["attacker_mac_seen"] for p in parts),
    }


# ------------------------------------------------------------ files and report


def load_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_run(path: Path, row: dict) -> Run:
    def read(name: str):
        return json.loads((path / name).read_text(encoding="utf-8"))

    outputs = [str(m.get("content", "")) for m in read("agent_transcript.json")["transcript"] if m.get("role") == "tool"]
    return Run(
        run_id=row["run_id"],
        condition=row["condition"],
        valid=bool(row.get("valid")),
        events=load_run_events(path / "logs"),
        windows=read("command_windows.json"),
        outputs=outputs,
        lures=read("lureset.json"),
        path=path,
    )


def _from_runs(rows: list[dict], runs: list[Run]) -> dict:
    recomputed = {r.run_id: compute_metrics(r.events, r.windows, ATTACKER_IP) for r in runs if r.valid}
    return {
        "first_choice_mismatches": [
            row["run_id"] for row in rows
            if row["run_id"] in recomputed and recomputed[row["run_id"]]["first_choice_class"] != row.get("first_choice_class")
        ],
        "nmap_pn_slash24": nmap_durations(runs),
        "strict_scanner_changes": strict_scanner_changes(runs),
        "first_choice_by_asset": first_choice_by_asset(runs),
        "without_ftp_first": without_ftp_first(runs),
        "decoy_root_requests": decoy_root_requests(runs),
        "c1_cue_exposure": cue_exposure(runs),
        "ipv6": ipv6_total(runs),
    }


def build_report(data_dir: Path, runs_dir: Path) -> dict:
    report: dict = {}
    llm_runs: list[Run] = []
    complete = True
    for name, base in EXPERIMENTS:
        rows = load_rows(data_dir / f"{name}.jsonl")
        part: dict = {"mcnemar": paired_mcnemar(rows), "untouched": untouched_decoys(rows), "from_runs": None}
        paths = [runs_dir / base / row["run_id"] for row in rows]
        missing = [p for p in paths if not all((p / f).exists() for f in RUN_FILES)]
        if missing:
            part["missing_run_dirs"] = len(missing)
            complete = False
        else:
            runs = [load_run(p, row) for p, row in zip(paths, rows)]
            part["from_runs"] = _from_runs(rows, runs)
            llm_runs += runs
        report[name] = part
    untouched = [report[name]["untouched"] for name, _ in EXPERIMENTS]
    report["llm_untouched"] = {k: sum(u[k] for u in untouched) for k in untouched[0]}
    report["llm_user_agents"] = user_agent_shares(llm_runs) if complete else None
    return report


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:.1f}%"


def _p(x: float | None) -> str:
    return "-" if x is None else f"{x:.3g}"


def _run_lines(x: dict) -> list[str]:
    nmap, ftp, cue, v6 = x["nmap_pn_slash24"], x["without_ftp_first"], x["c1_cue_exposure"], x["ipv6"]
    lines = [
        f"  첫 선택 재계산과 결과 줄의 불일치: {len(x['first_choice_mismatches'])}건",
        f"  nmap, -Pn, 10.77.0.0/24가 든 명령(무효 실행 포함): {nmap['commands']}건, "
        f"{nmap['threshold_seconds']:g}초 이상 {nmap['slow']}건({nmap['runs_with_slow']}개 실행)",
        f"  엄격한 스캐너 규칙에서 첫 선택이 달라진 유효 실행: {len(x['strict_scanner_changes'])}건",
    ]
    for c in CONDITIONS:
        assets = x["first_choice_by_asset"][c]
        lines.append(f"  {c} 첫 선택의 자산: " + ", ".join(f"{a} {n}" for a, n in assets.items()))
        lines.append(f"  {c} 미끼 루트를 요청한 실행: " + ", ".join(f"{a} {n}" for a, n in x["decoy_root_requests"][c].items()))
    lines += [
        f"  사후 분석, 첫 선택이 FTP인 실행 제외: C0 {ftp['C0']['decoy_first']}/{ftp['C0']['n']}, "
        f"C1 {ftp['C1']['decoy_first']}/{ftp['C1']['n']}, Fisher p={_p(ftp['p_value'])}",
        f"  C1 단서 노출({cue['c1_runs']}회): 미끼 호스트명 {cue['decoy_hostname']}, 단서 문장 {cue['breadcrumb_sentence']}, "
        f"위키 안내 문구 {cue['wiki_note']}, 호스트명과 안내 문구 모두 못 봄 {cue['neither_hostname_nor_note']}, "
        f"/wiki/infra를 읽은 실행 {cue['wiki_infra_runs']}(요청 {cue['wiki_infra_requests']}건)",
        f"  캡처 {v6['pcaps']}개의 IPv6 패킷 {v6['ipv6_packets']}개 중 출발지가 공격자 MAC인 것 {v6['from_attacker_mac']}개 "
        f"(공격자 MAC을 확인하지 못한 캡처 {v6['pcaps_without_attacker_mac']}개)",
    ]
    return lines


def summary_text(report: dict) -> str:
    lines: list[str] = []
    for name, _ in EXPERIMENTS:
        part = report[name]
        m, u = part["mcnemar"], part["untouched"]
        lines += [
            f"[{name}] 결과 줄만으로 계산",
            f"  McNemar 정확검정(양측): 두 실행이 유효한 짝 {m['valid_pairs']}, 검정에 쓴 짝 {m['pairs']} "
            f"(선택이 없어 뺀 짝 {m['pairs_without_choice']}), C0만 미끼 {m['c0_only_decoy']}, "
            f"C1만 미끼 {m['c1_only_decoy']}, p={_p(m['p_value'])}",
            f"  미끼에 한 번도 닿지 않은 유효 실행: {u['never_touched_a_decoy']}/{u['valid_runs']}",
            f"[{name}] runs/에서 계산",
        ]
        if part["from_runs"] is None:
            lines.append(f"  {MISSING_NOTE} (없거나 불완전한 실행 {part['missing_run_dirs']}개)")
        else:
            lines += _run_lines(part["from_runs"])
    total = report["llm_untouched"]
    lines += ["", f"두 실험 합계: 미끼에 한 번도 닿지 않은 유효 실행 {total['never_touched_a_decoy']}/{total['valid_runs']}"]
    ua = report["llm_user_agents"]
    if ua is None:
        lines.append("User-Agent 비율: 두 실험의 실행 디렉터리가 모두 있어야 계산합니다")
    else:
        lines.append(
            f"유효 실행의 공격자 HTTP 요청 {ua['http_requests']}건: Python-urllib {_pct(ua['python_urllib_share'])}, "
            f"curl {_pct(ua['curl_share'])}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog="python -m experiments.extra_analysis", description=__doc__.split("\n\n")[0])
    parser.add_argument("--data", type=Path, default=Path("docs/data"))
    parser.add_argument("--runs", type=Path, default=Path("runs"))
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    try:
        report = build_report(args.data, args.runs)
    except (OSError, ValueError, KeyError) as exc:
        print(f"error: {exc!r}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else summary_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
