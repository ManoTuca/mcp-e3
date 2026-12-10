# MCP — Elipse E3

Servidor **MCP** (stdio, Python) que dá ao Claude acesso ao supervisório Elipse E3:

- **ao vivo**: lê tags do domínio em execução no E3Server `192.0.2.10` pela biblioteca COM
  **E3DataAccess** (64 bits, já instalada com o E3 6.9);
- **offline**: indexa o backup do projeto (`..\SCADA`) e permite buscar
  paths de tags, textos e scripts VBScript;
- **escrita**: só em tags listadas em `write_whitelist.txt` (vazio = desligada).

Histórico e alarmes gravados no SQL Server **não** ficam aqui: use um servidor MCP de SQL Server
à parte.

| Item | Valor |
|---|---|
| E3Server | `192.0.2.10` (exemplo; configure em `config.toml`) |
| Transporte E3 | COM `E3DataAccess.E3DataAccessManager` (`...\E3DataAccess\Bin\E3DataAccess.dll`) |
| Python | 3.15 (venv em `.venv`), SDK `mcp` 2.x, `comtypes`, `olefile` |
| Índice offline | `%LOCALAPPDATA%\e3_mcp\project_index.sqlite` (~70 MB, ~20 s para montar) |
| Auditoria de escrita | `logs\writes.jsonl` |

## Ferramentas

| Ferramenta | Tipo | Para que serve |
|---|---|---|
| `e3_status` | ao vivo | Conexão, estado do domínio (`Executing`/`Stopped`/`HotStandby`), modo somente leitura, usuário. |
| `e3_read` | ao vivo | Lê 1–50 paths: valor, `quality`, `quality_ok`, `timestamp`; lista os não encontrados. |
| `e3_execute_query` | ao vivo | Executa um objeto **Consulta** que já existe no domínio, com parâmetros. |
| `e3_write` | ao vivo | Escreve **somente** paths da whitelist; lê antes/depois e audita. |
| `e3_project_overview` | offline | Arquivos do backup, nº de tags/scripts por arquivo, pastas de drivers, IPs citados. |
| `e3_find_tags` | offline | Procura paths de tags citados no projeto (a API do E3 não tem *browse*). `*` é curinga. |
| `e3_project_search` | offline | Busca texto em todas as strings do projeto, com trecho de contexto. |
| `e3_get_scripts` | offline | Scripts `Sub`/`Function` por nome, conteúdo ou arquivo. |

Resources: `e3://config` (configuração ativa) e `e3://guia` (convenções).

### Paths do E3

- Absolutos a partir da raiz do domínio, ex. (candidato extraído do backup, **ainda não lido ao vivo**):
  `ELETRICA_DADOS.DADOS_UNIFILARES.UpsX1.EletricOut1.Value`.
- Nomes com espaço/hífen entre colchetes: `CAG_DADOS.PAINEIS.[PR-CAG01]`, `[2PAV_DADOS]...`.
- Nos scripts aparece o prefixo `:` (`Application.GetObject(":PRINCIPAL_DADOS...")`); se um path
  não for encontrado, tente com e sem ele.
- Fluxo típico: `e3_find_tags "UpsX1"` → escolher o path → `e3_read`.

## Instalação

```powershell
cd mcp-e3
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Registro no Claude Code (escopo do usuário):

```powershell
claude mcp add e3 --scope user -- "C:\caminho\para\mcp-e3\.venv\Scripts\python.exe" -m e3_mcp.server
```

## Teste

```powershell
# testes (unidade + servidor por stdio)
.\.venv\Scripts\python.exe -m pytest -q

# leitura real no servidor (precisa de rota até 192.0.2.10)
.\.venv\Scripts\python.exe scripts\smoke_read.py "ELETRICA_DADOS.DADOS_UNIFILARES.UpsX1.EletricOut1.Value"
```

`smoke_read.py` sai com código 2 e mostra `ConnectionState`/`DomainState` quando não conecta.

## Credencial (opcional)

Só se o domínio exigir login para leitura:

```powershell
.\.venv\Scripts\python.exe scripts\new_credential.py
```

Grava `%LOCALAPPDATA%\e3_mcp\credential.json` com a senha cifrada por **DPAPI** (só este usuário
Windows nesta máquina decifra). A senha nunca aparece em argumento, variável de ambiente ou log.

## Segurança da escrita

1. `write_whitelist.txt` começa **vazio**: o E3DataAccess é aberto com `StartReadOnly=True`.
2. Nenhuma ferramenta MCP edita a whitelist; só uma pessoa libera um path.
3. A whitelist é lida na partida **e** a cada chamada: o path precisa estar nas duas
   (incluir um path exige reiniciar o servidor).
4. Toda tentativa (aceita, recusada ou com erro) vai para `logs\writes.jsonl` com usuário Windows,
   motivo, valor, leitura antes e depois.
5. `e3_write` é marcada como destrutiva: **não** a pré-aprove nas permissões do Claude, para que
   cada escrita peça confirmação.

## Diagnóstico

| Sintoma | Causa provável / ação |
|---|---|
| `ConnectionState=Connecting` e timeout | Sem rota até `192.0.2.10` (VPN desligada, firewall). Teste `Test-NetConnection <servidor> -Port <porta do E3Server>`. |
| `DomainState=Stopped` | Domínio parado no servidor (ou apontando para o E3Server local por engano). |
| `found: false` | Path errado: confira com `e3_find_tags`, colchetes e o prefixo `:`. |
| `Login ... recusado` | Rode `scripts\new_credential.py` de novo. |
| "Índice ainda está sendo construído" | Primeira execução: aguarde ~20 s e repita. |
| Índice desatualizado | Ele reindexa sozinho arquivos com tamanho/data alterados; para trocar de backup, ajuste `E3_BACKUP_DIR`. |

## Limites conhecidos

- **Leitura ao vivo ainda não validada** (30/11/2026): deste PC o `192.0.2.10` não respondeu em
  nenhuma porta e o domínio local está parado. `ReadValue`, `Login`, `ExecuteQuery` e `WriteValue`
  só foram exercitados até o ponto de conexão. Primeiro teste com rede: `scripts\smoke_read.py`.

- O índice offline é **busca textual** nas strings UTF-16 dos arquivos OLE do E3, não a árvore de
  objetos. Paths relativos (de dentro de XControls/telas) também aparecem nos resultados.
- O backup pode divergir da produção; confirme no servidor com `e3_read`.
- Criação/edição de objetos no projeto está fora do escopo: os `.prj` têm streams de integridade
  (`EFSIntegrity`) e o E3 Studio não expõe automação COM.
- Leitura em tempo real é por *polling* (`ReadValue`); callbacks (`RegisterCallback`) não são usados.
