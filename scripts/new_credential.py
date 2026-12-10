"""Grava (ou remove) a credencial do usuário E3, cifrada por DPAPI.

Só é necessária se o domínio exigir login para leitura via E3DataAccess.

    .venv\\Scripts\\python.exe scripts\\new_credential.py            # pede usuário e senha
    .venv\\Scripts\\python.exe scripts\\new_credential.py --remover
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from e3_mcp import credential  # noqa: E402
from e3_mcp.config import load_settings  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--remover", action="store_true")
    a = ap.parse_args()
    path = load_settings().credential_file
    if a.remover:
        path.unlink(missing_ok=True)
        print(f"Credencial removida: {path}")
        return 0
    user = input("Usuário E3: ").strip()
    pwd = getpass.getpass("Senha (não aparece): ")
    if not user or not pwd:
        print("Usuário e senha são obrigatórios.")
        return 1
    credential.save(path, user, pwd)
    assert credential.load(path) == (user, pwd)
    print(f"Credencial gravada (DPAPI, só este usuário Windows decifra): {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
