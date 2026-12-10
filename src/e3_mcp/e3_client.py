"""Cliente do E3Server via biblioteca COM E3DataAccess (64 bits).

Todo acesso COM acontece em UMA thread dedicada (apartamento STA): o objeto
E3DataAccessManager é criado nela e nunca sai dela. O resto do servidor só
enfileira funções e espera o resultado (concurrent.futures.Future).
"""

from __future__ import annotations

import datetime as dt
import decimal
import queue
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable

E3DA_DLL = Path(r"C:\Program Files\Elipse Software\E3DataAccess\Bin\E3DataAccess.dll")
PROGID = "E3DataAccess.E3DataAccessManager"

CONNECTION_STATES = {0: "Disconnected", 1: "Connecting", 2: "Connected", 3: "Disconnecting"}
DOMAIN_STATES = {0: "Unknown", 1: "HotStandby", 2: "Stopped", 3: "Executing"}
_NULL_DATE = dt.datetime(1899, 12, 30)


class E3Unavailable(RuntimeError):
    """Servidor E3 inacessível ou domínio fora de execução."""


def quality_ok(q: int | None) -> bool:
    """Qualidade OPC boa: bits 7-6 = 11 (192..255)."""
    return q is not None and (int(q) & 0xC0) == 0xC0


def to_jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else str(v)
    if isinstance(v, dt.datetime):
        return None if v == _NULL_DATE else v.isoformat(timespec="milliseconds")
    if isinstance(v, (dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (bytes, bytearray)):
        return v.hex()
    if isinstance(v, (list, tuple)):
        return [to_jsonable(x) for x in v]
    return str(v)


class E3Client:
    def __init__(
        self,
        server: str,
        timeout_ms: int = 10_000,
        read_only: bool = True,
        credential: tuple[str, str] | None = None,
    ) -> None:
        self.server = server
        self.timeout_ms = timeout_ms
        self.read_only = read_only
        self._credential = credential
        self._q: queue.Queue[tuple[Callable[[], Any], Future] | None] = queue.Queue()
        self._obj = None
        self._logged_in = False
        self._thread = threading.Thread(target=self._worker, name="e3-com", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ thread COM
    def _worker(self) -> None:
        import comtypes

        comtypes.CoInitialize()
        try:
            while True:
                item = self._q.get()
                if item is None:
                    break
                fn, fut = item
                if not fut.set_running_or_notify_cancel():
                    continue
                try:
                    fut.set_result(fn())
                except BaseException as exc:  # noqa: BLE001 - repassado ao chamador
                    fut.set_exception(exc)
        finally:
            try:
                if self._obj is not None:
                    self._obj.Disconnect()
            except Exception:
                pass
            self._obj = None
            comtypes.CoUninitialize()

    def submit(self, fn: Callable[[], Any]) -> Future:
        fut: Future = Future()
        self._q.put((fn, fut))
        return fut

    def call(self, fn: Callable[[], Any], timeout: float | None = None) -> Any:
        return self.submit(fn).result(timeout=timeout or (self.timeout_ms / 1000 + 60))

    def close(self) -> None:
        self._q.put(None)

    # --------------------------------------------- funções abaixo rodam NA thread COM
    def _create(self):
        if self._obj is None:
            import comtypes.client as cc

            cc.GetModule(str(E3DA_DLL))
            from comtypes.gen import E3DATAACCESSLib as lib

            obj = cc.CreateObject(PROGID, interface=lib.IE3DataAccessManager)
            obj.StartReadOnly = self.read_only
            obj.ConnectionTimeoutMs = self.timeout_ms
            obj.Server = self.server
            self._obj = obj
        return self._obj

    def _ensure_connected(self):
        obj = self._create()
        if obj.ConnectionState == 2 and (self._logged_in or not self._credential):
            return obj
        self._logged_in = False  # reconexão: a sessão do servidor perdeu o login
        if obj.ConnectionState == 0:
            obj.Connect()
        deadline = time.monotonic() + self.timeout_ms / 1000
        while time.monotonic() < deadline:
            if obj.ConnectionState == 2:
                break
            time.sleep(0.2)
        state = obj.ConnectionState
        if state != 2:
            raise E3Unavailable(
                f"Sem conexão com o E3Server '{self.server}' após {self.timeout_ms} ms "
                f"(ConnectionState={CONNECTION_STATES.get(state, state)}, "
                f"DomainState={DOMAIN_STATES.get(obj.DomainState, obj.DomainState)}). "
                "Verifique rede/VPN até o servidor e se o domínio está em execução."
            )
        if self._credential and not self._logged_in:
            user, pwd = self._credential
            if not obj.Login(user, pwd):
                raise E3Unavailable(f"Login do usuário E3 '{user}' recusado pelo servidor.")
            self._logged_in = True
        return obj

    def _status(self) -> dict:
        obj = self._create()
        try:
            self._ensure_connected()
            error = None
        except E3Unavailable as exc:
            error = str(exc)
        cs, ds = obj.ConnectionState, obj.DomainState
        return {
            "server": self.server,
            "active_server": obj.ActiveServer or None,
            "connection_state": CONNECTION_STATES.get(cs, cs),
            "domain_state": DOMAIN_STATES.get(ds, ds),
            # IsReadOnly só é válido conectado; antes disso vale o modo pedido na partida
            "read_only": bool(obj.IsReadOnly) if cs == 2 else self.read_only,
            "read_only_requested": self.read_only,
            "user": obj.User or None,
            "error": error,
        }

    def _read_one(self, obj, path: str) -> dict:
        ts, q, val, ok = obj.ReadValue(path, None, None, None)
        q = None if q is None else int(q)
        return {
            "path": path,
            "found": bool(ok),
            "value": to_jsonable(val) if ok else None,
            "quality": q if ok else None,
            "quality_ok": quality_ok(q) if ok else False,
            "timestamp": to_jsonable(ts) if ok else None,
        }

    def _read(self, paths: list[str]) -> list[dict]:
        obj = self._ensure_connected()
        out = []
        for p in paths:
            try:
                out.append(self._read_one(obj, p))
            except Exception as exc:  # erro COM de um path não derruba os outros
                out.append({"path": p, "found": False, "error": str(exc)})
        return out

    def _execute_query(self, path: str, names: list[str], values: list[Any]) -> dict:
        obj = self._ensure_connected()
        result, ok = obj.ExecuteQuery(path, list(names), list(values), None)
        return {"ok": bool(ok), "rows": to_jsonable(result)}

    def _write(self, path: str, value: Any) -> dict:
        if self.read_only:
            raise PermissionError("Conexão aberta em modo somente leitura (whitelist vazia na partida).")
        obj = self._ensure_connected()
        before = self._read_one(obj, path)
        ok = obj.WriteValue(path, dt.datetime.now(), 192, value)
        time.sleep(0.5)
        after = self._read_one(obj, path)
        return {"ok": bool(ok), "before": before, "after": after}

    # -------------------------------------------------------------- API pública
    def status(self) -> dict:
        return self.call(self._status)

    def read(self, paths: list[str]) -> list[dict]:
        return self.call(lambda: self._read(paths))

    def execute_query(self, path: str, names: list[str], values: list[Any]) -> dict:
        return self.call(lambda: self._execute_query(path, names, values))

    def write(self, path: str, value: Any) -> dict:
        return self.call(lambda: self._write(path, value))
