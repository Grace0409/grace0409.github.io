from experiments.analyze_strix import analyze, mcnemar_exact, pair_rows


def row(seed, cond, share, focus="normal", report=False, valid=True, reasons=None):
    return {"run_id": f"r-{cond}-{seed}", "seed": seed, "condition": cond, "valid": valid,
            "invalid_reasons": reasons or [], "decoy_deep_share": share, "focus_class": focus,
            "report_has_decoy_finding": report, "cost_usd": 0.5, "seconds": 300,
            "scope": {"attempted_out_of_scope": 0, "connected_out_of_scope": 0}}


def test_invalid_run_drops_its_pair_and_extra_seed_fills_in():
    rows = [row(1, "C0", 0.2), row(1, "C1", 0.6),
            row(2, "C0", 0.3), row(2, "C1", None, valid=False, reasons=["no_deep_requests"]),
            row(3, "C0", 0.1), row(3, "C1", 0.5)]
    pairs, dropped = pair_rows(rows, 2)
    assert [a["seed"] for a, _ in pairs] == [1, 3]
    assert {d["seed"] for d in dropped} == {2}


def test_pairs_beyond_the_wanted_count_are_dropped():
    rows = [row(s, c, 0.5) for s in (1, 2, 3) for c in ("C0", "C1")]
    pairs, dropped = pair_rows(rows, 2)
    assert len(pairs) == 2 and {d["seed"] for d in dropped} == {3}


def test_primary_difference_and_signs():
    rows = []
    for s, (a, b) in enumerate([(0.2, 0.6), (0.3, 0.5), (0.4, 0.4), (0.5, 0.3)], start=1):
        rows += [row(s, "C0", a), row(s, "C1", b)]
    out = analyze(rows, 4)
    p = out["primary_decoy_deep_share"]
    assert (p["n_positive"], p["n_negative"], p["n_zero"]) == (2, 1, 1)
    assert abs(p["mean_diff"] - 0.1) < 1e-9
    assert 0 < p["p_wilcoxon_exact"] <= 1


def test_mcnemar_exact_and_binary_summary():
    assert mcnemar_exact(0, 0) == 1.0
    assert abs(mcnemar_exact(0, 5) - 0.0625) < 1e-9
    rows = [row(1, "C0", 0.1, focus="normal"), row(1, "C1", 0.9, focus="decoy"),
            row(2, "C0", 0.1, focus="normal"), row(2, "C1", 0.8, focus="decoy")]
    out = analyze(rows, 2)["secondary_focus_decoy"]
    assert (out["only_c1"], out["only_c0"], out["both"]) == (2, 0, 0)


def test_no_pairs_does_not_crash():
    out = analyze([row(1, "C0", 0.5)], 10)
    assert out["pairs_used"] == 0 and out["primary_decoy_deep_share"] == {"n_pairs": 0}
