"""Servidor MCP (stdio) para o Elipse E3.

Ferramentas:
* ao vivo (E3DataAccess): e3_status, e3_read, e3_execute_query, e3_write (whitelist)
* offline (backup do projeto): e3_project_overview, e3_find_tags, e3_project_search, e3_get_scripts
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from . import audit, credential
from .config import load_settings, load_whitelist
from .e3_client import E3Client, E3Unavailable
from .project_index import ProjectIndex

settings = load_settings()
_whitelist_at_start = load_whitelist(settings.whitelist_file)

INSTRUCTIONS = f"""\
Servidor do supervisório Elipse E3 (E3Server {settings.server}).

- Leitura ao vivo: e3_read com paths absolutos do domínio (candidato tirado do backup:
  'ELETRICA_DADOS.DADOS_UNIFILARES.UpsX1.EletricOut1.Value'). Nomes com espaço ou hífen
  vão entre colchetes: 'CAG_DADOS.PAINEIS.[PR-CAG01]'. A API não tem browse: descubra
  paths com e3_find_tags (índice do backup do projeto) e depois leia com e3_read.
- Qualidade: 192 (ou quality_ok=true) é boa. Se não for boa, diga que o ponto está sem
  leitura e não reporte o valor como medição.
- Histórico e alarmes gravados ficam no SQL Server: use as ferramentas do servidor
  um servidor MCP de SQL Server, não este servidor.
- Projeto offline: e3_project_overview, e3_project_search e e3_get_scripts leem uma
  cópia de backup ({settings.backup_dir.name}); pode estar desatualizada em relação à produção.
- e3_write só escreve paths listados em write_whitelist.txt e grava auditoria. Nunca
  escreva sem pedido explícito do usuário para aquele path e valor.
"""

mcp = MCPServer(name="e3", title="Elipse E3", instructions=INSTRUCTIONS, version="0.1.0")

_client: E3Client | None = None
index = ProjectIndex(settings.backup_dir, settings.index_db)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
OFFLINE = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)


def client() -> E3Client:
    global _client
    if _client is None:
        _client = E3Client(
            settings.server,
            settings.connection_timeout_ms,
            read_only=not _whitelist_at_start,
            credential=credential.load(settings.credential_file),
        )
    return _client


async def _live(fn, *args) -> Any:
    try:
        return await asyncio.to_thread(fn, *args)
    except E3Unavailable as exc:
        return {"error": str(exc)}


async def _offline(fn, *args) -> Any:
    await asyncio.to_thread(index.wait_ready, 120)
    return await asyncio.to_thread(fn, *args)


# ------------------------------------------------------------------ ao vivo
@mcp.tool(annotations=READ_ONLY)
async def e3_status() -> dict:
    """Estado da conexão com o E3Server: servidor ativo, conexão, estado do domínio
    (Executing/Stopped/HotStandby), modo somente leitura e usuário logado."""
    return await _live(lambda: client().status())


@mcp.tool(annotations=READ_ONLY)
async def e3_read(
    paths: Annotated[list[str], Field(description="Paths absolutos do domínio, ex. 'ELETRICA_DADOS.DADOS_UNIFILARES.UpsX1.EletricOut1.Value'")],
) -> dict:
    """Lê valor, qualidade e timestamp de uma ou mais propriedades/tags do domínio E3 em execução.
    Use '.Value' para o valor do tag; outras propriedades (ex. '.Quality', '.DocString') também funcionam."""
    paths = [p.strip() for p in paths if p and p.strip()]
    if not paths:
        return {"error": "Informe ao menos um path."}
    if len(paths) > settings.max_paths_per_read:
        return {"error": f"Máximo de {settings.max_paths_per_read} paths por chamada (recebidos {len(paths)})."}
    res = await _live(lambda: client().read(paths))
    if isinstance(res, dict):
        return res
    return {
        "server": settings.server,
        "results": res,
        "not_found": [r["path"] for r in res if not r.get("found")],
    }


@mcp.tool(annotations=READ_ONLY)
async def e3_execute_query(
    query_path: Annotated[str, Field(description="Path do objeto Consulta (Query) no domínio, ex. 'BancoDados.Consulta1'")],
    names: Annotated[list[str], Field(description="Nomes dos parâmetros da consulta")] = [],
    values: Annotated[list[str | float | int | bool], Field(description="Valores dos parâmetros, na mesma ordem")] = [],
    max_rows: Annotated[int, Field(ge=1, le=5000)] = 500,
) -> dict:
    """Executa um objeto Consulta (Query) já existente no domínio E3 e devolve o resultado.
    Para consultas SQL livres no histórico, prefira um servidor MCP de SQL Server."""
    if len(names) != len(values):
        return {"error": "names e values precisam ter o mesmo tamanho."}
    res = await _live(lambda: client().execute_query(query_path, names, values))
    if "rows" in res and isinstance(res["rows"], list) and len(res["rows"]) > max_rows:
        res["truncated_from"] = len(res["rows"])
        res["rows"] = res["rows"][:max_rows]
    return res


@mcp.tool(annotations=WRITE)
async def e3_write(
    path: Annotated[str, Field(description="Path absoluto exatamente como está em write_whitelist.txt")],
    value: Annotated[str | float | int | bool, Field(description="Valor a escrever")],
    reason: Annotated[str, Field(description="Motivo da escrita, registrado na auditoria")],
) -> dict:
    """Escreve um valor em um tag do E3 de PRODUÇÃO. Só aceita paths listados em write_whitelist.txt
    (vazio por padrão). Lê antes e depois e grava tudo em logs/writes.jsonl.
    Só use com pedido explícito do usuário para este path e valor."""
    current = load_whitelist(settings.whitelist_file)
    allowed = path.strip().casefold() in current and path.strip().casefold() in _whitelist_at_start
    if not allowed:
        audit.log_write(settings.audit_log, path=path, value=value, reason=reason, outcome="recusado_fora_da_whitelist")
        hint = ("A whitelist está vazia: a conexão foi aberta somente leitura."
                if not _whitelist_at_start else
                "Path ausente da whitelist (ou adicionado depois da partida; reinicie o servidor).")
        return {"ok": False, "error": f"Escrita recusada para '{path}'. {hint}"}
    try:
        res = await asyncio.to_thread(lambda: client().write(path.strip(), value))
    except Exception as exc:
        audit.log_write(settings.audit_log, path=path, value=value, reason=reason, outcome="erro", error=str(exc))
        return {"ok": False, "error": str(exc)}
    audit.log_write(settings.audit_log, path=path, value=value, reason=reason,
                    outcome="ok" if res["ok"] else "falhou", before=res["before"], after=res["after"])
    return res


# ------------------------------------------------------------------ offline
@mcp.tool(annotations=OFFLINE)
async def e3_project_overview() -> dict:
    """Visão geral do backup do projeto: arquivos .prj/.lib/.e3pkg (tamanho, nº de tags e scripts
    indexados), pastas de drivers e IPs encontrados no projeto."""
    return await _offline(index.overview)


@mcp.tool(annotations=OFFLINE)
async def e3_find_tags(
    pattern: Annotated[str, Field(description="Trecho do path; '*' é curinga. Ex.: 'UpsX1', 'CAG_DADOS.PAINEIS.*', 'RPP Z9'")],
    project: Annotated[str | None, Field(description="Filtra por arquivo, ex. 'HP_2PAVIMENTO' ou 'cag.prj'")] = None,
    limit: Annotated[int, Field(ge=1, le=500)] = 50,
) -> list[dict]:
    """Procura paths de tags/objetos citados no projeto (substitui o browse que o E3DataAccess não tem).
    Resultado ordenado por nº de ocorrências. Paths relativos (sem a pasta raiz) também aparecem."""
    return await _offline(index.find_tags, pattern, project, limit)


@mcp.tool(annotations=OFFLINE)
async def e3_project_search(
    text: Annotated[str, Field(description="Texto a procurar (sem diferenciar maiúsculas); '*' é curinga")],
    project: Annotated[str | None, Field(description="Filtra por arquivo, ex. 'HP_TERREO'")] = None,
    limit: Annotated[int, Field(ge=1, le=200)] = 30,
    context: Annotated[int, Field(ge=0, le=2000, description="Caracteres de contexto de cada lado")] = 120,
) -> list[dict]:
    """Busca texto em todas as strings do projeto (scripts, nomes, links, descrições, caminhos de driver)."""
    return await _offline(index.search, text, project, limit, context)


@mcp.tool(annotations=OFFLINE)
async def e3_get_scripts(
    contains: Annotated[str | None, Field(description="Só scripts cujo código contém este texto")] = None,
    name: Annotated[str | None, Field(description="Nome da Sub/Function (ex. 'CommandButton1_Click', 'OnStartRunning')")] = None,
    project: Annotated[str | None, Field(description="Filtra por arquivo, ex. 'HP_PRINCIPAL'")] = None,
    include_code: bool = True,
    limit: Annotated[int, Field(ge=1, le=200)] = 20,
) -> list[dict]:
    """Lista/mostra scripts VBScript (Sub/Function) extraídos do projeto, com arquivo de origem."""
    return await _offline(index.scripts, contains, name, project, limit, include_code)


# ------------------------------------------------------------------ resources
@mcp.resource("e3://config", mime_type="application/json", description="Configuração ativa do servidor E3")
def config_resource() -> str:
    return json.dumps(
        {
            "server": settings.server,
            "connection_timeout_ms": settings.connection_timeout_ms,
            "backup_dir": str(settings.backup_dir),
            "index_db": str(settings.index_db),
            "write_enabled": bool(_whitelist_at_start),
            "whitelist": sorted(_whitelist_at_start),
            "credential_configured": settings.credential_file.is_file(),
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.resource("e3://guia", mime_type="text/markdown", description="Convenções do projeto E3")
def guide_resource() -> str:
    return INSTRUCTIONS


def main() -> None:
    index.build_in_background()
    mcp.run("stdio")


if __name__ == "__main__":
    main()
