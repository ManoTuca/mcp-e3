"""Teste de fumaça: conecta ao E3Server e lê um ou mais paths.

Uso:
    .venv\\Scripts\\python.exe scripts\\smoke_read.py "Dados.Pasta.Tag.Value" [...] [--server 192.0.2.10]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from e3_mcp import credential  # noqa: E402
from e3_mcp.config import load_settings  # noqa: E402
from e3_mcp.e3_client import E3Client  # noqa: E402


def main() -> int:
    s = load_settings()
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--server", default=s.server)
    ap.add_argument("--timeout-ms", type=int, default=s.connection_timeout_ms)
    a = ap.parse_args()

    client = E3Client(a.server, a.timeout_ms, read_only=True, credential=credential.load(s.credential_file))
    try:
        st = client.status()
        print(json.dumps(st, ensure_ascii=False, indent=2))
        if st["error"]:
            return 2
        if a.paths:
            print(json.dumps(client.read(a.paths), ensure_ascii=False, indent=2))
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
