"""Teste ponta a ponta: sobe o servidor por stdio e chama as ferramentas.

As ferramentas offline precisam do backup do projeto. As ao vivo só verificam que o
servidor responde com erro claro quando o E3Server está inacessível (ou com dados, se estiver).
"""

import json
import sys
from pathlib import Path

import anyio
import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

from e3_mcp.config import load_settings

ROOT = Path(__file__).resolve().parents[1]
settings = load_settings()
needs_backup = pytest.mark.skipif(not settings.backup_dir.is_dir(), reason="backup do projeto ausente")


def _params(**env):
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "e3_mcp.server"],
        cwd=str(ROOT),
        env={"E3_CONNECTION_TIMEOUT_MS": "3000", **env},
    )


def _payload(result):
    if getattr(result, "structured_content", None) is not None:
        sc = result.structured_content
        return sc.get("result", sc) if isinstance(sc, dict) else sc
    return json.loads(result.content[0].text)


async def _run(fn, **env):
    async with Client(_params(**env), read_timeout_seconds=180) as c:
        return await fn(c)


def test_lists_tools_and_resources():
    async def go(c):
        tools = {t.name for t in (await c.list_tools()).tools}
        res = {str(r.uri) for r in (await c.list_resources()).resources}
        return tools, res

    tools, res = anyio.run(_run, go)
    assert {"e3_status", "e3_read", "e3_execute_query", "e3_write", "e3_project_overview",
            "e3_find_tags", "e3_project_search", "e3_get_scripts"} <= tools
    assert {"e3://config", "e3://guia"} <= res


@needs_backup
def test_offline_tools():
    async def go(c):
        ov = _payload(await c.call_tool("e3_project_overview", {}))
        tags = _payload(await c.call_tool("e3_find_tags", {"pattern": "UpsX1", "limit": 5}))
        found = _payload(await c.call_tool("e3_project_search", {"text": "Modbus_GMG", "limit": 3}))
        scripts = _payload(await c.call_tool("e3_get_scripts", {"contains": "GetObject", "limit": 2}))
        return ov, tags, found, scripts

    ov, tags, found, scripts = anyio.run(_run, go)
    assert len(ov["files"]) > 10
    assert any("UpsX1" in t["path"] for t in tags)
    assert found and "Modbus_GMG" in found[0]["snippet"]
    assert scripts and "GetObject" in scripts[0]["code"]


def test_write_refused_with_empty_whitelist(tmp_path):
    wl = tmp_path / "wl.txt"
    wl.write_text("", encoding="utf-8")
    log = tmp_path / "writes.jsonl"

    async def go(c):
        return _payload(await c.call_tool("e3_write", {"path": "X.Y.Value", "value": 1, "reason": "teste"}))

    res = anyio.run(lambda: _run(go, E3_WRITE_WHITELIST=str(wl), E3_AUDIT_LOG=str(log)))
    assert res["ok"] is False and "recusada" in res["error"]
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert rec["outcome"] == "recusado_fora_da_whitelist"


def test_status_reports_clearly():
    async def go(c):
        return _payload(await c.call_tool("e3_status", {}))

    st = anyio.run(_run, go)
    assert "connection_state" in st or "error" in st
    if st.get("connection_state") != "Connected":
        assert st.get("error")
