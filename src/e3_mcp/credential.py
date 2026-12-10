"""Credencial do usuário E3 cifrada por DPAPI (escopo do usuário Windows atual).

Sem dependências: usa CryptProtectData/CryptUnprotectData via ctypes.
O arquivo só pode ser decifrado pelo mesmo usuário na mesma máquina.
"""

from __future__ import annotations

import base64
import ctypes
import json
from ctypes import wintypes
from pathlib import Path

_crypt32 = ctypes.windll.crypt32
_kernel32 = ctypes.windll.kernel32

_ENTROPY = b"e3_mcp"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _to_blob(data: bytes) -> tuple[_Blob, ctypes.Array]:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _from_blob(blob: _Blob) -> bytes:
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        _kernel32.LocalFree(blob.pbData)


def protect(data: bytes) -> bytes:
    src, _k1 = _to_blob(data)
    ent, _k2 = _to_blob(_ENTROPY)
    out = _Blob()
    if not _crypt32.CryptProtectData(ctypes.byref(src), "e3_mcp", ctypes.byref(ent), None, None, 0, ctypes.byref(out)):
        raise ctypes.WinError()
    return _from_blob(out)


def unprotect(data: bytes) -> bytes:
    src, _k1 = _to_blob(data)
    ent, _k2 = _to_blob(_ENTROPY)
    out = _Blob()
    if not _crypt32.CryptUnprotectData(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0, ctypes.byref(out)):
        raise ctypes.WinError()
    return _from_blob(out)


def save(path: Path, user: str, password: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "user": user,
        "password_dpapi": base64.b64encode(protect(password.encode("utf-8"))).decode("ascii"),
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def load(path: Path) -> tuple[str, str] | None:
    """Devolve (usuário, senha) ou None se não houver credencial gravada."""
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    pwd = unprotect(base64.b64decode(payload["password_dpapi"])).decode("utf-8")
    return payload["user"], pwd
