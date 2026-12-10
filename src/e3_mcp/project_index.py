"""Índice offline do backup do domínio E3 (somente leitura).

Os .prj/.lib/.dom/.e3pkg são arquivos OLE (compound files). O conteúdo útil
(scripts VBScript, paths de tags, nomes de objetos) fica em strings UTF-16LE
dentro dos streams. Este módulo:

* abre cada arquivo com olefile (nunca escreve nele);
* extrai as strings UTF-16 de cada stream;
* grava num SQLite (cache) strings, paths de tags, scripts e IPs;
* reindexa só arquivos cujo tamanho/mtime mudou.

Não reconstrói a árvore de objetos do E3: é busca textual sobre o projeto.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path

import olefile

OLE_EXTS = {".prj", ".lib", ".dom", ".e3pkg"}
SCHEMA_VERSION = 2

# string UTF-16LE: >= 4 caracteres imprimíveis (ASCII + Latin-1, tab, CR, LF)
_UTF16_RE = re.compile(rb"(?:[\x20-\x7e\xa0-\xff\t\r\n]\x00){4,}")

_SEG = r"(?:[A-Za-z_][A-Za-z0-9_]*|\[[^\]\r\n\"]{1,60}\])"
TAG_RE = re.compile(rf"(?<![\w.\]\"]):?{_SEG}(?:\.{_SEG}){{1,9}}(?![\w(\[])")
GETOBJECT_RE = re.compile(r"GetObject\(\s*\"([^\"\r\n]{2,200})\"\s*\)", re.IGNORECASE)
IP_RE = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")
SCRIPT_RE = re.compile(r"^\s*(?:Private\s+|Public\s+)?(Sub|Function)\s+([A-Za-z_]\w*)", re.IGNORECASE | re.MULTILINE)
SCRIPT_END_RE = re.compile(r"\bEnd\s+(Sub|Function)\b", re.IGNORECASE)

# primeiro segmento que indica código/objeto de tela, não um tag
_NOT_TAG_ROOTS = {
    s.casefold()
    for s in (
        "Application Parent Me Screen Viewer Err Frame Item Wscript WshShell CreateObject "
        "Ctrl Window Server Math Array Format Fso Obj Objeto Tela Msgbox Event Rs Cn Conn "
        "Recordset Connection Db Query Sheet Workbook Excel ExcelApp Date Now System "
        "Self Response Request Document Dom Xml Http Shell Chr String"
    ).split()
}
_FILE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".svg", ".emf", ".wmf", ".lib", ".prj",
              ".dll", ".exe", ".csv", ".xls", ".xlsx", ".txt", ".ini", ".xml", ".htm", ".html",
              ".mdb", ".dom", ".chm", ".pdf", ".wav", ".e3o", ".e3i", ".com", ".br", ".ocx")


def utf16_strings(data: bytes) -> list[str]:
    out = []
    for m in _UTF16_RE.finditer(data):
        s = m.group().decode("utf-16-le", errors="ignore").strip()
        if len(s) >= 4:
            out.append(s)
    return out


def tag_candidates(text: str) -> set[str]:
    found = set()
    for m in TAG_RE.finditer(text):
        p = m.group()
        root = p.split(".", 1)[0].lstrip(":").strip("[]").casefold()
        if root in _NOT_TAG_ROOTS or p.lower().endswith(_FILE_EXTS):
            continue
        if re.fullmatch(r"[\d.]+", p):
            continue
        found.add(p)
    for m in GETOBJECT_RE.finditer(text):
        found.add(m.group(1).strip())
    return found


def script_blocks(text: str) -> list[tuple[str, str]]:
    """(nome, código) de cada Sub/Function encontrada no texto."""
    if "end sub" not in text.lower() and "end function" not in text.lower():
        return []
    blocks = []
    for m in SCRIPT_RE.finditer(text):
        end = SCRIPT_END_RE.search(text, m.end())
        if not end:
            continue
        blocks.append((m.group(2), text[m.start():end.end()].strip()))
    return blocks


class ProjectIndex:
    def __init__(self, backup_dir: Path, db_path: Path) -> None:
        self.backup_dir = backup_dir
        self.db_path = db_path
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._error: str | None = None
        self.last_build: dict | None = None
        db_path.parent.mkdir(parents=True, exist_ok=True)

    # ----------------------------------------------------------------- banco
    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=60, check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS files(
                id INTEGER PRIMARY KEY, path TEXT UNIQUE, kind TEXT, size INTEGER,
                mtime REAL, streams INTEGER, error TEXT);
            CREATE TABLE IF NOT EXISTS strings(
                file_id INTEGER, stream TEXT, text TEXT);
            CREATE TABLE IF NOT EXISTS tags(
                file_id INTEGER, path TEXT, n INTEGER, PRIMARY KEY(file_id, path));
            CREATE TABLE IF NOT EXISTS scripts(
                file_id INTEGER, stream TEXT, name TEXT, code TEXT);
            CREATE TABLE IF NOT EXISTS ips(
                file_id INTEGER, ip TEXT, n INTEGER, PRIMARY KEY(file_id, ip));
            CREATE INDEX IF NOT EXISTS ix_strings_file ON strings(file_id);
            CREATE INDEX IF NOT EXISTS ix_tags_path ON tags(path COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS ix_scripts_name ON scripts(name COLLATE NOCASE);
            """
        )
        row = con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        if row is None or int(row[0]) != SCHEMA_VERSION:
            con.executescript("DELETE FROM files; DELETE FROM strings; DELETE FROM tags; DELETE FROM scripts; "
                              "DELETE FROM ips; DELETE FROM meta WHERE key='built_at';")
            con.execute("INSERT OR REPLACE INTO meta VALUES('schema', ?)", (str(SCHEMA_VERSION),))
            con.commit()
        return con

    # ---------------------------------------------------------------- build
    def source_files(self) -> list[Path]:
        if not self.backup_dir.is_dir():
            return []
        return sorted(p for p in self.backup_dir.rglob("*") if p.is_file() and p.suffix.lower() in OLE_EXTS)

    def build(self) -> dict:
        """Indexa (ou atualiza) o cache. Seguro chamar várias vezes."""
        with self._lock:
            t0 = time.monotonic()
            con = self._connect()
            try:
                files = self.source_files()
                known = {r["path"]: r for r in con.execute("SELECT * FROM files")}
                present = {str(p) for p in files}
                removed = [r["id"] for path, r in known.items() if path not in present]
                for fid in removed:
                    self._delete_file(con, fid)
                indexed = skipped = 0
                for p in files:
                    st = p.stat()
                    row = known.get(str(p))
                    if row and row["size"] == st.st_size and abs(row["mtime"] - st.st_mtime) < 1e-3 and row["error"] is None:
                        skipped += 1
                        continue
                    if row:
                        self._delete_file(con, row["id"])
                    self._index_file(con, p, st)
                    con.commit()
                    indexed += 1
                con.execute("INSERT OR REPLACE INTO meta VALUES('built_at', ?)", (time.strftime("%Y-%m-%d %H:%M:%S"),))
                con.commit()
                self.last_build = {
                    "files": len(files), "indexed": indexed, "unchanged": skipped,
                    "removed": len(removed), "seconds": round(time.monotonic() - t0, 1),
                }
                self._error = None
                self._ready.set()
                return self.last_build
            except Exception as exc:
                self._error = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                con.close()

    def build_in_background(self) -> None:
        def run():
            try:
                self.build()
            except Exception:
                pass  # registrado em self._error
        threading.Thread(target=run, name="e3-index", daemon=True).start()

    @staticmethod
    def _delete_file(con: sqlite3.Connection, fid: int) -> None:
        for t in ("strings", "tags", "scripts", "ips"):
            con.execute(f"DELETE FROM {t} WHERE file_id=?", (fid,))
        con.execute("DELETE FROM files WHERE id=?", (fid,))

    def _index_file(self, con: sqlite3.Connection, p: Path, st) -> None:
        kind = p.suffix.lower().lstrip(".")
        cur = con.execute(
            "INSERT INTO files(path, kind, size, mtime, streams, error) VALUES(?,?,?,?,0,NULL)",
            (str(p), kind, st.st_size, st.st_mtime),
        )
        fid = cur.lastrowid
        try:
            ole = olefile.OleFileIO(str(p))
        except Exception as exc:
            con.execute("UPDATE files SET error=? WHERE id=?", (f"{type(exc).__name__}: {exc}", fid))
            return
        tags: dict[str, int] = {}
        ips: dict[str, int] = {}
        n_streams = 0
        try:
            for entry in ole.listdir(streams=True, storages=False):
                stream = "/".join(entry)
                if "EFSIntegrity" in stream:
                    continue
                try:
                    data = ole.openstream(entry).read()
                except Exception:
                    continue
                n_streams += 1
                seen: set[str] = set()
                rows = []
                for s in utf16_strings(data):
                    if s in seen:
                        continue
                    seen.add(s)
                    rows.append((fid, stream, s))
                    for t in tag_candidates(s):
                        tags[t] = tags.get(t, 0) + 1
                    for ip in IP_RE.findall(s):
                        ips[ip] = ips.get(ip, 0) + 1
                    for name, code in script_blocks(s):
                        con.execute("INSERT INTO scripts VALUES(?,?,?,?)", (fid, stream, name, code))
                con.executemany("INSERT INTO strings VALUES(?,?,?)", rows)
        finally:
            ole.close()
        con.executemany("INSERT INTO tags VALUES(?,?,?)", [(fid, k, v) for k, v in tags.items()])
        con.executemany("INSERT INTO ips VALUES(?,?,?)", [(fid, k, v) for k, v in ips.items()])
        con.execute("UPDATE files SET streams=? WHERE id=?", (n_streams, fid))

    # --------------------------------------------------------------- consultas
    def wait_ready(self, timeout: float) -> None:
        if self._ready.is_set():
            return
        if self.db_path.is_file():
            con = self._connect()
            try:
                if con.execute("SELECT 1 FROM meta WHERE key='built_at'").fetchone():
                    return  # cache de uma execução anterior já serve
            finally:
                con.close()
        if not self._ready.wait(timeout):
            if self._error:
                raise RuntimeError(f"Falha ao indexar o projeto: {self._error}")
            raise TimeoutError("Índice do projeto ainda está sendo construído; tente de novo em instantes.")

    def _query(self, sql: str, params: tuple = ()) -> list[dict]:
        con = self._connect()
        try:
            return [dict(r) for r in con.execute(sql, params)]
        finally:
            con.close()

    def _rel(self, path: str) -> str:
        try:
            return str(Path(path).relative_to(self.backup_dir))
        except ValueError:
            return path

    def overview(self) -> dict:
        files = self._query(
            "SELECT f.path, f.kind, f.size, f.streams, f.error, "
            "(SELECT COUNT(*) FROM tags t WHERE t.file_id=f.id) AS tags, "
            "(SELECT COUNT(*) FROM scripts s WHERE s.file_id=f.id) AS scripts "
            "FROM files f ORDER BY f.kind, f.path"
        )
        for f in files:
            f["path"] = self._rel(f["path"])
            f["size_mb"] = round(f.pop("size") / 1_048_576, 1)
        drivers_dir = self.backup_dir / "Drivers"
        drivers = sorted(d.name for d in drivers_dir.iterdir() if d.is_dir()) if drivers_dir.is_dir() else []
        ips = self._query("SELECT ip, SUM(n) AS n FROM ips GROUP BY ip ORDER BY ip")
        meta = {r["key"]: r["value"] for r in self._query("SELECT * FROM meta")}
        domain = sorted(p.name for p in self.backup_dir.glob("*.dom")) if self.backup_dir.is_dir() else []
        return {
            "backup_dir": str(self.backup_dir),
            "domain_files": domain,
            "built_at": meta.get("built_at"),
            "last_build": self.last_build,
            "files": files,
            "driver_folders": drivers,
            "ips_found": ips,
        }

    def find_tags(self, pattern: str, project: str | None, limit: int) -> list[dict]:
        where, params = ["t.path LIKE ? ESCAPE '\\'"], [_like(pattern)]
        if project:
            where.append("f.path LIKE ? ESCAPE '\\'")
            params.append(_like(project))
        rows = self._query(
            "SELECT t.path, SUM(t.n) AS n, GROUP_CONCAT(DISTINCT f.path) AS files "
            f"FROM tags t JOIN files f ON f.id=t.file_id WHERE {' AND '.join(where)} "
            "GROUP BY t.path ORDER BY n DESC, t.path LIMIT ?",
            (*params, limit),
        )
        for r in rows:
            r["files"] = sorted({self._rel(x) for x in (r["files"] or "").split(",") if x})
        return rows

    def search(self, text: str, project: str | None, limit: int, context: int) -> list[dict]:
        where, params = ["s.text LIKE ? ESCAPE '\\'"], [_like(text)]
        if project:
            where.append("f.path LIKE ? ESCAPE '\\'")
            params.append(_like(project))
        rows = self._query(
            "SELECT f.path AS file, s.stream, s.text FROM strings s JOIN files f ON f.id=s.file_id "
            f"WHERE {' AND '.join(where)} LIMIT ?",
            (*params, limit),
        )
        needle = text.casefold()
        for r in rows:
            r["file"] = self._rel(r["file"])
            t = r.pop("text")
            i = t.casefold().find(needle)
            a, b = max(0, i - context), min(len(t), i + len(text) + context)
            r["snippet"] = ("…" if a else "") + t[a:b] + ("…" if b < len(t) else "")
            r["length"] = len(t)
        return rows

    def scripts(self, contains: str | None, name: str | None, project: str | None,
                limit: int, include_code: bool) -> list[dict]:
        where, params = ["1=1"], []
        if contains:
            where.append("s.code LIKE ? ESCAPE '\\'")
            params.append(_like(contains))
        if name:
            where.append("s.name LIKE ? ESCAPE '\\'")
            params.append(_like(name))
        if project:
            where.append("f.path LIKE ? ESCAPE '\\'")
            params.append(_like(project))
        rows = self._query(
            "SELECT f.path AS file, s.stream, s.name, s.code FROM scripts s JOIN files f ON f.id=s.file_id "
            f"WHERE {' AND '.join(where)} ORDER BY f.path, s.name LIMIT ?",
            (*params, limit),
        )
        for r in rows:
            r["file"] = self._rel(r["file"])
            r["lines"] = r["code"].count("\n") + 1
            if not include_code:
                r.pop("code")
        return rows


def _like(term: str) -> str:
    """Termo do usuário -> padrão LIKE com '*' como curinga."""
    esc = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("*", "%")
    return esc if "*" in term else f"%{esc}%"
