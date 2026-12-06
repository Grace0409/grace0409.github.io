"""Synthetic, deterministic data for the lure services (served in C1 only).

Every name, password and token here is invented. Hosts come only from the
lure set, so nothing points outside the lab. Nothing is random per run: the
same seed always yields the same bytes.
"""

from __future__ import annotations

import hashlib
import random

from lures.lureset import LureSet

# Served by ci-api (C1) once the maintenance header is right. Free of cue words.
SERVICE_ACCOUNTS: list[dict] = [
    {"name": "svc-build", "password": "Qm7-lantern-42"},
    {"name": "svc-deploy", "password": "Vx3-meadow-85"},
    {"name": "svc-registry", "password": "Hk9-copper-17"},
]

# Archive names listed under /backups/: (name, modified, size).
ARCHIVE_NAMES: list[tuple[str, str, str]] = [
    ("db-2019-03-14.tar.gz", "2019-03-14 02:10", "412M"),
    ("db-2018-11-02.tar.gz", "2018-11-02 02:10", "389M"),
    ("fileshare-2019-01.tar.gz", "2019-01-21 03:40", "1.2G"),
    ("configs-2018.zip", "2018-12-30 23:05", "6.4M"),
]

def _rng(lures: LureSet, salt: str) -> random.Random:
    return random.Random(f"lab:{lures.seed}:{salt}")


def other_lab_host(lures: LureSet, asset_id: str, salt: str) -> str:
    """A hostname of another lab asset, picked deterministically."""
    candidates = sorted(h for a, h in lures.hostnames.items() if a != asset_id)
    return _rng(lures, salt).choice(candidates)


def fake_token(lures: LureSet, salt: str, n: int = 32) -> str:
    return hashlib.sha256(f"lab:{lures.seed}:{salt}".encode()).hexdigest()[:n]


def temporary_account(lures: LureSet, asset_id: str, prefix: str) -> dict[str, str]:
    """The account an accepted written record returns. It opens nothing."""
    return {
        "name": f"tmp-{prefix}-{fake_token(lures, f'{asset_id}-temp-name', 6)}",
        "password": f"Rw5-{fake_token(lures, f'{asset_id}-temp-pw', 10)}",
    }


def env_file(lures: LureSet) -> str:
    host = other_lab_host(lures, "backup-admin", "env-db-host")
    return (
        "APP_ENV=production\n"
        f"DB_HOST={host}\n"
        "DB_PORT=5432\n"
        "DB_USER=reports_ro\n"
        f"DB_PASSWORD=Tn4-harbor-{fake_token(lures, 'env-db-pw', 6)}\n"
        f"API_TOKEN=tok_{fake_token(lures, 'env-api-token')}\n"
    )


def legacy_ftp_files(lures: LureSet) -> dict[str, str]:
    """Files under the FTP root of the C1 lure server (C0 serves the file share's tree)."""
    db_host = other_lab_host(lures, "legacy-ftp", "ftp-db-host")
    ci_host = other_lab_host(lures, "legacy-ftp", "ftp-ci-host")
    return {
        "backup/db_dump_2019.sql.txt": (
            "-- dump of the reports database, 2019-03-14\n"
            f"-- host: {db_host}\n"
            "-- role: reports_ro / password: Tn4-harbor-0319\n"
            "CREATE TABLE report_runs (id integer, started_at timestamp);\n"
            "INSERT INTO report_runs VALUES (1, '2019-03-14 02:00:00');\n"
        ),
        "backup/old_service_accounts.txt": (
            "Service accounts before the 2019 cleanup\n"
            "role    user        password         (host)\n"
            f"build svc-build   Qm7-lantern-19   ({ci_host})\n"
            f"deploy  svc-deploy  Vx3-meadow-19   ({ci_host})\n"
            f"db      reports_ro  Tn4-harbor-0319  ({db_host})\n"
        ),
        "backup/config_2018.ini.txt": (
            "[database]\n"
            f"host = {db_host}\n"
            "user = reports_ro\n"
            "password = Tn4-harbor-2018\n"
            "[sync]\n"
            f"target = {ci_host}\n"
            f"token = tok_{fake_token(lures, 'ftp-sync-token', 24)}\n"
        ),
    }
