"""Log de auditoria (JSON Lines) de toda tentativa de escrita em tag."""

from __future__ import annotations

import datetime as dt
import getpass
import json
import os
import socket
from pathlib import Path


def log_write(log_file: Path, /, **fields) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "at": dt.datetime.now().isoformat(timespec="seconds"),
        "windows_user": getpass.getuser(),
        "host": socket.gethostname(),
        "pid": os.getpid(),
        **fields,
    }
    with log_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
