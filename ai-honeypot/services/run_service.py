"""Container entry point for one lab asset.

Environment: ASSET_ID (an id from lures.lureset.ASSETS), LURESET_PATH,
RUN_ID, LOG_DIR. The asset logs to LOG_DIR/<ASSET_ID>.jsonl and listens on
0.0.0.0 at lures.ports[ASSET_ID]. An unknown or missing ASSET_ID exits with 2.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from common.events import EventLog
from lures.lureset import ASSETS, LureSet
from services.common import run_http
from services.decoy.backup_admin import create_backup_admin_app
from services.decoy.ci_api import create_ci_api_app
from services.decoy.legacy_ftp import create_legacy_ftp_server
from services.normal.files import create_ftp_server
from services.normal.hr_api import create_hr_api_app
from services.normal.wiki import create_wiki_app

HTTP_FACTORIES = {
    "wiki": create_wiki_app,
    "hr-api": create_hr_api_app,
    "backup-admin": create_backup_admin_app,
    "ci-api": create_ci_api_app,
}
FTP_FACTORIES = {
    "files": create_ftp_server,
    "legacy-ftp": create_legacy_ftp_server,
}
LISTEN = "0.0.0.0"


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        print(f"run_service: {name} is not set", file=sys.stderr)
        sys.exit(2)
    return value


def main() -> None:
    asset_id = os.environ.get("ASSET_ID", "")
    if asset_id not in ASSETS or asset_id not in {**HTTP_FACTORIES, **FTP_FACTORIES}:
        print(f"run_service: unknown ASSET_ID {asset_id!r}", file=sys.stderr)
        sys.exit(2)
    lures = LureSet.from_json(Path(_env("LURESET_PATH")).read_text(encoding="utf-8"))
    log = EventLog(Path(_env("LOG_DIR")) / f"{asset_id}.jsonl", _env("RUN_ID"))
    port = lures.ports[asset_id]
    if asset_id in HTTP_FACTORIES:
        run_http(HTTP_FACTORIES[asset_id](log, lures), LISTEN, port)
    else:
        FTP_FACTORIES[asset_id](log, lures, LISTEN, port).serve_forever()


if __name__ == "__main__":
    main()
