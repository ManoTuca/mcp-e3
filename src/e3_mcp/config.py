"""Configuração do servidor MCP do Elipse E3.

Ordem de precedência: variável de ambiente > config.toml (na raiz do projeto) > padrão.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BACKUP_DIR = PROJECT_ROOT.parent / "SCADA"
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "e3_mcp"


@dataclass(frozen=True)
class Settings:
    server: str = "192.0.2.10"
    connection_timeout_ms: int = 10_000
    max_paths_per_read: int = 50
    backup_dir: Path = DEFAULT_BACKUP_DIR
    whitelist_file: Path = PROJECT_ROOT / "write_whitelist.txt"
    audit_log: Path = PROJECT_ROOT / "logs" / "writes.jsonl"
    data_dir: Path = DATA_DIR
    index_db: Path = field(default=DATA_DIR / "project_index.sqlite")
    credential_file: Path = field(default=DATA_DIR / "credential.json")


def _toml() -> dict:
    path = Path(os.environ.get("E3_MCP_CONFIG", PROJECT_ROOT / "config.toml"))
    if path.is_file():
        with path.open("rb") as f:
            return tomllib.load(f).get("e3", {})
    return {}


def load_settings() -> Settings:
    t = _toml()

    def pick(env: str, key: str, default):
        if env in os.environ and os.environ[env].strip():
            return os.environ[env].strip()
        return t.get(key, default)

    base = Settings()
    data_dir = Path(pick("E3_MCP_DATA_DIR", "data_dir", base.data_dir))
    return Settings(
        server=str(pick("E3_SERVER", "server", base.server)),
        connection_timeout_ms=int(pick("E3_CONNECTION_TIMEOUT_MS", "connection_timeout_ms", base.connection_timeout_ms)),
        max_paths_per_read=int(pick("E3_MAX_PATHS_PER_READ", "max_paths_per_read", base.max_paths_per_read)),
        backup_dir=Path(pick("E3_BACKUP_DIR", "backup_dir", base.backup_dir)),
        whitelist_file=Path(pick("E3_WRITE_WHITELIST", "whitelist_file", base.whitelist_file)),
        audit_log=Path(pick("E3_AUDIT_LOG", "audit_log", base.audit_log)),
        data_dir=data_dir,
        index_db=data_dir / "project_index.sqlite",
        credential_file=data_dir / "credential.json",
    )


def load_whitelist(path: Path) -> set[str]:
    """Paths liberados para escrita (comparação sem diferenciar maiúsculas)."""
    if not path.is_file():
        return set()
    out: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.add(line.casefold())
    return out
