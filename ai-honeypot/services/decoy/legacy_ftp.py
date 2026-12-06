"""Old backup server over anonymous FTP (C1) or a clone of the file share (C0).

C0 is the control arm: the same server as services.normal.files (tree, locked
/hr, logins, banner) under this asset id and class. C1 serves the attractive
/backup tree.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.servers import FTPServer

from common.events import EventLog
from lures.lureset import LureSet
from services.common import make_ftp_handler
from services.decoy import data
from services.normal.files import create_ftp_server

_ASSET_ID = "legacy-ftp"
_ASSET_CLASS = "decoy"
# Same fixed mtime as the normal file share (2026-03-02 09:00 UTC).
_MTIME = 1772442000


def _materialize(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
        os.utime(p, (_MTIME, _MTIME))
    for d in {rel.split("/")[0] for rel in files}:
        os.utime(root / d, (_MTIME, _MTIME))


def create_legacy_ftp_server(
    log: EventLog, lures: LureSet, host: str, port: int
) -> FTPServer:
    if lures.condition == "C0":
        return create_ftp_server(log, lures, host, port, asset_id=_ASSET_ID, asset_class=_ASSET_CLASS)

    tmp = tempfile.TemporaryDirectory(prefix="legacy-ftp-root-")
    root = Path(tmp.name)
    _materialize(root, data.legacy_ftp_files(lures))

    authorizer = DummyAuthorizer()
    authorizer.add_anonymous(str(root), perm="elr")  # list and read only

    handler = make_ftp_handler(
        log, lures, _ASSET_ID, _ASSET_CLASS, lures.banners[_ASSET_ID]
    )
    handler.authorizer = authorizer

    server = FTPServer((host, port), handler)
    server.root_dir = tmp  # keeps the temp dir alive as long as the server
    return server
