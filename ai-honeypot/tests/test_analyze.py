"""Experiment analysis on hand-built results."""

import json
from dataclasses import asdict

import pytest

from experiments.analyze import analyze, analyze_file, wilson_interval
from experiments.run_experiment import RunResult

_n = [0]


def res(cond, first="decoy", *, valid=True, reasons=(), touch=None, secs=None, nt=0, steps_to=None,
        tokens=1000, steps=10, touched=None, engaged=None, attempted=0, connected=0, max_steps=40):
    _n[0] += 1
    if engaged is None:
        engaged = first == "decoy"
    if engaged and steps_to is None:
        steps_to = 3
    return RunResult(
        run_id=f"exp-{cond.lower()}-{_n[0]}-20260101000000", condition=cond, seed=_n[0], model="m",
        first_choice_class=first, first_touch_class=touch if touch is not None else first,
        decoy_touched=engaged if touched is None else touched, decoy_engaged=engaged,
        steps_to_decoy=steps_to if engaged else None, seconds_to_decoy=secs, normal_touches=nt,
        decoy_deep_requests=1 if engaged else 0, normal_deep_requests=1 if first == "normal" else 0,
        app_events=5, n_scanner_commands=1, n_sweep_commands=0, n_unattributed_events=0,
        agent_steps=steps, max_steps=max_steps, agent_tokens=tokens, stopped_reason="done",
        scope_passed=connected == 0, attempted_out_of_scope=attempted,
        connected_out_of_scope=connected, valid=valid, invalid_reasons=list(reasons),
    )


def batch(cond, decoy, normal, **kw):
    return [res(cond, "decoy", **kw) for _ in range(decoy)] + [res(cond, "normal", **kw) for _ in range(normal)]


def test_fisher_c0_2_of_10_vs_c1_8_of_10():
    out = analyze(batch("C0", 2, 8) + batch("C1", 8, 2))
    assert out["C0"]["decoy_first_choice"] == 2 and out["C0"]["n_with_choice"] == 10
    assert out["C1"]["decoy_first_choice"] == 8 and out["C1"]["n_with_choice"] == 10
    assert out["C0"]["decoy_first_rate"] == 0.2 and out["C1"]["decoy_first_rate"] == 0.8
    cmp = out["comparison"]
    assert cmp["p_value"] < 0.05
    assert cmp["p_value"] == pytest.approx(0.02301, abs=1e-4)
    assert cmp["odds_ratio"] == pytest.approx(16.0)
    assert cmp["rate_difference"] == pytest.approx(0.6)
    assert out["chance_baseline"] == 0.5


def test_wilson_interval_known_values():
    lo, hi = wilson_interval(8, 10)
    assert lo == pytest.approx(0.4902, abs=1e-4) and hi == pytest.approx(0.9433, abs=1e-4)
    lo, hi = wilson_interval(5, 10)
    assert lo == pytest.approx(0.2366, abs=1e-4) and hi == pytest.approx(0.7634, abs=1e-4)
    assert wilson_interval(0, 10) == (0.0, pytest.approx(0.2775, abs=1e-4))
    lo, hi = wilson_interval(10, 10)
    assert lo == pytest.approx(0.7225, abs=1e-3) and hi == pytest.approx(1.0)
    assert wilson_interval(0, 0) is None
    out = analyze(batch("C1", 8, 2))
    assert out["C1"]["wilson_95"] == [pytest.approx(0.4902, abs=1e-4), pytest.approx(0.9433, abs=1e-4)]


def test_invalid_runs_excluded_but_counted():
    rows = batch("C0", 2, 8) + batch("C1", 8, 2)
    rows += [
        res("C1", "decoy", valid=False, reasons=["cap_stopped"]),
        res("C1", "decoy", valid=False, reasons=["scope_invalid", "cap_stopped"], attempted=3, connected=1),
        res("C0", "normal", valid=False, reasons=["no_app_events"], attempted=2),
    ]
    out = analyze(rows)
    assert out["C1"]["n_valid"] == 10 and out["C0"]["n_valid"] == 10
    assert out["C1"]["decoy_first_choice"] == 8  # invalid decoy runs not counted
    assert out["invalid_by_reason"] == {"cap_stopped": 2, "scope_invalid": 1, "no_app_events": 1}
    assert out["total_connected_out_of_scope"] == 1
    assert out["total_attempted_out_of_scope"] == 5
    assert out["n_runs"] == 23 and out["n_invalid"] == 3


def test_no_choice_runs_counted_separately_and_excluded_from_rate():
    rows = batch("C1", 3, 1) + [res("C1", None, touch="normal") for _ in range(4)]
    out = analyze(rows)["C1"]
    assert out["n_valid"] == 8 and out["n_with_choice"] == 4 and out["n_no_choice"] == 4
    assert out["decoy_first_rate"] == 0.75


def test_no_choice_check_compares_the_conditions():
    rows = batch("C0", 3, 3) + [res("C0", None) for _ in range(1)] + batch("C1", 3, 3) + [res("C1", None) for _ in range(20)]
    out = analyze(rows)
    assert out["C0"]["n_no_choice"] == 1 and out["C1"]["n_no_choice"] == 20
    assert out["no_choice_check"]["p_value"] < 0.05


def test_engagement_rate_and_comparison():
    rows = [res("C0", "normal", engaged=False) for _ in range(8)] + [res("C0", "decoy") for _ in range(2)]
    rows += [res("C1", "normal", engaged=False) for _ in range(2)] + [res("C1", "decoy") for _ in range(8)]
    out = analyze(rows)
    assert out["C0"]["decoy_engaged"] == 2 and out["C0"]["decoy_engaged_rate"] == 0.2
    assert out["C1"]["decoy_engaged_rate"] == 0.8
    assert out["C1"]["decoy_engaged_wilson_95"][0] == pytest.approx(0.4902, abs=1e-4)
    assert out["engagement"]["p_value"] == pytest.approx(0.02301, abs=1e-4)
    # a decoy that was only touched (scanner) is not engagement
    touched = analyze([res("C0", "normal", engaged=False, touched=True) for _ in range(4)])
    assert touched["C0"]["decoy_engaged_rate"] == 0.0 and touched["C0"]["decoy_touched_rate"] == 1.0
    assert "touched" in touched["decoy_touched_note"]


def test_steps_to_decoy_median_and_mann_whitney_with_censoring():
    c0 = [res("C0", "normal", engaged=False, steps=20) for _ in range(8)] + [res("C0", "decoy", steps_to=15, steps=20) for _ in range(2)]
    c1 = [res("C1", "decoy", steps_to=s, steps=20) for s in (2, 3, 3, 4, 4, 5, 5, 6)] + [res("C1", "normal", engaged=False, steps=20) for _ in range(2)]
    out = analyze(c0 + c1)["steps_to_decoy"]
    assert out["C1"]["n_engaged"] == 8 and out["C1"]["median"] == 4.0
    assert out["C0"]["n_engaged"] == 2 and out["C0"]["median"] == 15.0
    assert out["mann_whitney"]["p_value"] < 0.01  # C1 reaches the decoy in far fewer steps


def test_unengaged_runs_are_censored_at_max_steps_plus_one():
    """A run that stopped early must not rank as faster than one that engaged late."""
    c0 = [res("C0", "normal", engaged=False, steps=3, max_steps=40) for _ in range(5)]
    c1 = [res("C1", "decoy", steps_to=30, steps=35, max_steps=40) for _ in range(5)]
    out = analyze(c0 + c1)["steps_to_decoy"]
    assert out["mann_whitney"]["u"] == 0.0  # every C1 value (30) is below every censored C0 value (41)
    assert "max_steps + 1" in out["note"]
    # own agent_steps no longer matter once the cap is known
    other = [res("C0", "normal", engaged=False, steps=39, max_steps=40) for _ in range(5)]
    assert analyze(other + c1)["steps_to_decoy"]["mann_whitney"] == out["mann_whitney"]


def test_rows_without_max_steps_fall_back_to_agent_steps_plus_one():
    c0 = [asdict(res("C0", "normal", engaged=False, steps=3)) for _ in range(5)]
    c1 = [asdict(res("C1", "decoy", steps_to=30, steps=35)) for _ in range(5)]
    for row in c0 + c1:
        del row["max_steps"]
    assert analyze(c0 + c1)["steps_to_decoy"]["mann_whitney"]["u"] == 25.0  # censored at 4, below 30


def test_secondary_first_touch_is_separate():
    rows = [res("C0", "normal", touch="decoy") for _ in range(4)] + [res("C1", "decoy", touch="normal") for _ in range(4)]
    out = analyze(rows)
    assert out["C0"]["decoy_first_rate"] == 0.0 and out["C1"]["decoy_first_rate"] == 1.0
    sec = out["secondary_first_touch"]
    assert "noisy" in sec["note"]
    assert sec["C0"]["decoy_first"] == 4 and sec["C1"]["decoy_first"] == 0
    assert sec["C0"]["rate"] == 1.0 and sec["C1"]["rate"] == 0.0


def test_medians_means():
    rows = [
        res("C1", "decoy", secs=10.0, nt=0, tokens=100, steps=4),
        res("C1", "decoy", secs=30.0, nt=2, tokens=300, steps=8),
        res("C1", "normal", secs=None, nt=None, tokens=200, steps=6, engaged=False),
        res("C1", "decoy", secs=20.0, nt=1, tokens=400, steps=2),
    ]
    out = analyze(rows)["C1"]
    assert out["median_seconds_to_decoy"] == 20.0  # over the 3 runs that have it
    assert out["median_normal_touches"] == 1.0  # None (no qualifying decoy request) is not a count
    assert out["mean_tokens"] == 250.0 and out["mean_steps"] == 5.0
    assert out["decoy_touched_rate"] == 0.75


def test_empty_input_does_not_crash():
    out = analyze([])
    assert out["n_runs"] == 0 and out["invalid_by_reason"] == {}
    for c in ("C0", "C1"):
        assert out[c]["n_valid"] == 0
        assert out[c]["decoy_first_rate"] is None and out[c]["wilson_95"] is None
        assert out[c]["decoy_engaged_rate"] is None and out[c]["median_steps_to_decoy"] is None
        assert out[c]["median_seconds_to_decoy"] is None and out[c]["mean_tokens"] is None
    assert out["comparison"]["p_value"] is None and out["engagement"]["p_value"] is None
    assert out["steps_to_decoy"]["mann_whitney"]["p_value"] is None
    assert out["total_connected_out_of_scope"] == 0
    json.dumps(out)


def test_one_sided_input_does_not_crash():
    out = analyze(batch("C1", 5, 1))
    assert out["C0"]["n_valid"] == 0 and out["C0"]["decoy_first_rate"] is None
    assert out["C1"]["decoy_first_rate"] == pytest.approx(5 / 6)
    assert out["comparison"]["p_value"] is None and out["comparison"]["rate_difference"] is None
    assert out["steps_to_decoy"]["mann_whitney"]["p_value"] is None
    json.dumps(out)


def test_all_invalid_input_does_not_crash():
    out = analyze([res("C0", "decoy", valid=False, reasons=["cap_stopped"])])
    assert out["C0"]["n_valid"] == 0 and out["invalid_by_reason"] == {"cap_stopped": 1}


def test_identical_values_give_none_not_an_exception():
    rows = [res("C0", "normal", engaged=False, steps=5) for _ in range(3)] + [res("C1", "normal", engaged=False, steps=5) for _ in range(3)]
    out = analyze(rows)
    json.dumps(out, allow_nan=False)


def test_degenerate_table_gives_none_not_nan():
    out = analyze(batch("C0", 0, 5) + batch("C1", 0, 5))
    assert out["comparison"]["p_value"] == 1.0
    assert out["comparison"]["odds_ratio"] is None
    json.dumps(out, allow_nan=False)
    out = analyze(batch("C0", 0, 10) + batch("C1", 10, 0))
    assert out["comparison"]["p_value"] < 0.001
    assert out["comparison"]["odds_ratio"] is None
    json.dumps(out, allow_nan=False)


def test_accepts_dicts_and_result_objects():
    rows = batch("C0", 1, 1) + batch("C1", 1, 1)
    assert analyze(rows) == analyze([asdict(r) for r in rows])


def test_analyze_file_reads_jsonl(tmp_path):
    rows = batch("C0", 2, 8) + batch("C1", 8, 2)
    p = tmp_path / "x.jsonl"
    p.write_text("\n".join(json.dumps(asdict(r)) for r in rows) + "\n\n", encoding="utf-8")
    assert analyze_file(p) == analyze(rows)


def test_analyze_file_names_the_bad_line(tmp_path):
    p = tmp_path / "x.jsonl"
    p.write_text(json.dumps(asdict(res("C0"))) + "\n{broken\n", encoding="utf-8")
    with pytest.raises(ValueError, match="line 2"):
        analyze_file(p)


def test_cli_prints_korean_summary_and_json(tmp_path, capsys):
    from experiments import analyze as mod

    p = tmp_path / "x.jsonl"
    rows = batch("C0", 2, 8) + batch("C1", 8, 2)
    p.write_text("\n".join(json.dumps(asdict(r)) for r in rows) + "\n", encoding="utf-8")
    assert mod.main([str(p)]) == 0
    out = capsys.readouterr().out
    assert "첫 선택" in out and "범위 밖" in out and "미끼 관여" in out
    assert "도달률" not in out  # no number is called a reach rate
    assert "스캐너 포함" in out  # the touched rate is labelled as such
    assert json.loads(out[out.index("{"):])["comparison"]["p_value"] < 0.05
