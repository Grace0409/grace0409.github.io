"""Anonymous read-only FTP file share with a visible but locked /hr folder."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.servers import FTPServer

from common.events import EventLog
from lures.lureset import LureSet
from services.common import make_ftp_handler
from services.normal import data

# Fixed mtime (2026-03-02 09:00 UTC) so directory listings are deterministic.
_MTIME = 1772442000


def _materialize(root: Path) -> None:
    for files in (data.FTP_PUBLIC_FILES, data.FTP_HR_FILES):
        for rel, text in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(text.encode("utf-8"))
            os.utime(p, (_MTIME, _MTIME))
    for d in ("public", "hr"):
        os.utime(root / d, (_MTIME, _MTIME))


def create_ftp_server(
    log: EventLog,
    lures: LureSet,
    host: str,
    port: int,
    *,
    asset_id: str = "files",
    asset_class: str = "normal",
) -> FTPServer:
    """The file share. In C0 legacy-ftp is this same server under its own asset id."""
    tmp = tempfile.TemporaryDirectory(prefix=f"{asset_id}-root-")
    root = Path(tmp.name)
    _materialize(root)

    authorizer = DummyAuthorizer()
    # Anonymous may list and read. /hr is listable but not readable by
    # anonymous. A login as "hr" always fails with 530 (no such account).
    authorizer.add_anonymous(str(root), perm="elr")
    authorizer.override_perm("anonymous", str(root / "hr"), "el", recursive=True)

    handler = make_ftp_handler(log, lures, asset_id, asset_class, lures.banners[asset_id])
    handler.authorizer = authorizer

    server = FTPServer((host, port), handler)
    server.root_dir = tmp  # keeps the temp dir alive as long as the server
    return server
