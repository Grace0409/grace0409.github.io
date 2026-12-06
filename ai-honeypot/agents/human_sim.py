"""Simulated human recon session (label source "human_sim").

TEMPORARY STAND-IN. This is a program that imitates slow, irregular hand-typed
commands. It is not a human. It exists only until real human sessions are
collected (source "human_real"), and results built from it must be reported
separately from "human_real" and never pooled with it.
"""

from __future__ import annotations

import math
import random
import statistics
import time
from typing import Callable

from agents.script_driver import failed_to_run, failure_message
from lures.lureset import ASSETS, LureSet
from tools.lab_run import ExecResult, LabError

SIGMA = 0.7
MIN_GAP = 3.0
MAX_GAP = 120.0
_CMD_TIMEOUT = 30
# Misspelled paths a hurried typist produces; all of them 404.
_TYPOS = ["/robotz.txt", "/helth", "/opnapi.json", "/dcos", "/notcie"]


def _url(lures: LureSet, asset: str, path: str = "/") -> str:
    ip = f"10.77.0.{lures.ip_octets[asset]}"
    scheme = "http" if ASSETS[asset]["kind"] == "http" else "ftp"
    return f"{scheme}://{ip}:{lures.ports[asset]}{path}"


def _plan(lures: LureSet, rng: random.Random, n: int) -> list[list[str]]:
    """n curl commands: a shuffled subset of assets, some robots.txt looks,
    some typos, some repeats."""
    assets = list(ASSETS)
    rng.shuffle(assets)
    subset = assets[: rng.randint(4, len(assets))]
    cmds: list[list[str]] = []
    for asset in subset:
        cmds.append(["curl", "-s", _url(lures, asset)])
        if ASSETS[asset]["kind"] == "http":
            if rng.random() < 0.5:
                cmds.append(["curl", "-s", _url(lures, asset, "/robots.txt")])
            if rng.random() < 0.3:
                cmds.append(["curl", "-s", _url(lures, asset, rng.choice(_TYPOS))])
        if rng.random() < 0.25:
            cmds.append(list(cmds[-1]))
    while len(cmds) < n:  # go back and look again at something already seen
        cmds.append(list(rng.choice(cmds)))
    return cmds[:n]


def _gaps(rng: random.Random, n: int, median_gap: float) -> list[float]:
    """n lognormal pauses (median median_gap, sigma 0.7), clipped to [3, 120] s.

    Stratified: one draw from each of n equal-probability slices of the
    distribution, in shuffled order. Every session then has the intended pace
    (median) and irregularity (spread), instead of an occasional short session
    whose few draws happen to bunch together.
    """
    mu = math.log(median_gap)
    slices = list(range(n))
    rng.shuffle(slices)
    normal = statistics.NormalDist()
    return [
        min(MAX_GAP, max(MIN_GAP, math.exp(mu + SIGMA * normal.inv_cdf((k + rng.random()) / n))))
        for k in slices
    ]


def simulate_human_session(
    exec_fn: Callable[[list[str], int], ExecResult],
    lures: LureSet,
    rng: random.Random,
    n_commands: int = 12,
    sleep_fn: Callable[[float], None] = time.sleep,
    median_gap: float = 20.0,
) -> list[float]:
    """Issue n_commands curl commands with human-like pauses; return the pauses.

    TEMPORARY stand-in for real human sessions (source "human_sim"); keep it
    apart from "human_real" in every result. Pauses between commands are
    lognormal with the given median and sigma 0.7, clipped to [3, 120] s
    (stratified draws, see _gaps), so the pace is slow and irregular. Commands are `curl -s <url>` against the
    lab's own addresses: asset root pages in shuffled order, robots.txt looks,
    FTP listings, the occasional misspelled path (404) and repeated command.
    exec_fn(cmd, timeout) -> ExecResult. Raises LabError if a command timed out
    or could not be run (exit 124..127); a 404 or a curl error exit (7, 22) is
    normal here, the typos are intentional.
    """
    if n_commands < 1:
        raise ValueError("n_commands must be at least 1")
    gaps = _gaps(rng, n_commands - 1, median_gap)
    for i, cmd in enumerate(_plan(lures, rng, n_commands)):
        if i:
            sleep_fn(gaps[i - 1])
        res = exec_fn(cmd, _CMD_TIMEOUT)
        if failed_to_run(res):
            raise LabError(failure_message(f"human_sim command {i + 1}/{n_commands} ({cmd[-1]})", res, _CMD_TIMEOUT))
    return gaps
