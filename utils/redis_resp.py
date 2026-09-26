from __future__ import annotations

import socket
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse


class RedisError(RuntimeError):
    pass


def _enc(s: Any) -> bytes:
    if s is None:
        s = ""
    if isinstance(s, bytes):
        return s
    return str(s).encode("utf-8")


def _build_cmd(parts: list[Any]) -> bytes:
    buf = bytearray()
    buf.extend(b"*")
    buf.extend(str(len(parts)).encode("ascii"))
    buf.extend(b"\r\n")
    for p in parts:
        b = _enc(p)
        buf.extend(b"$")
        buf.extend(str(len(b)).encode("ascii"))
        buf.extend(b"\r\n")
        buf.extend(b)
        buf.extend(b"\r\n")
    return bytes(buf)


def _read_line(sock: socket.socket) -> bytes:
    out = bytearray()
    while True:
        b = sock.recv(1)
        if not b:
            raise RedisError("redis_connection_closed")
        out.extend(b)
        if out.endswith(b"\r\n"):
            return bytes(out[:-2])


def _read_exact(sock: socket.socket, n: int) -> bytes:
    out = bytearray()
    while len(out) < n:
        chunk = sock.recv(n - len(out))
        if not chunk:
            raise RedisError("redis_connection_closed")
        out.extend(chunk)
    return bytes(out)


def _parse_resp(sock: socket.socket) -> Any:
    prefix = _read_exact(sock, 1)
    if prefix == b"+":
        return _read_line(sock).decode("utf-8", errors="replace")
    if prefix == b"-":
        msg = _read_line(sock).decode("utf-8", errors="replace")
        raise RedisError(msg)
    if prefix == b":":
        return int(_read_line(sock).decode("ascii", errors="replace") or "0")
    if prefix == b"$":
        n = int(_read_line(sock).decode("ascii", errors="replace") or "-1")
        if n < 0:
            return None
        data = _read_exact(sock, n)
        _read_exact(sock, 2)
        return data
    if prefix == b"*":
        n = int(_read_line(sock).decode("ascii", errors="replace") or "-1")
        if n < 0:
            return None
        return [_parse_resp(sock) for _ in range(n)]
    raise RedisError(f"redis_bad_prefix:{prefix!r}")


@dataclass(frozen=True)
class RedisConnInfo:
    host: str
    port: int
    password: str
    db: int
    ssl: bool


def parse_redis_url(url: str) -> RedisConnInfo:
    u = str(url or "").strip()
    if not u:
        raise ValueError("empty_redis_url")
    if "://" not in u:
        u = "redis://" + u
    pu = urlparse(u)
    host = pu.hostname or "127.0.0.1"
    port = int(pu.port or 6379)
    password = str(pu.password or "")
    db = 0
    if pu.path and pu.path.strip("/") and pu.path.strip("/").isdigit():
        db = int(pu.path.strip("/"))
    ssl = (pu.scheme or "").lower() in {"rediss", "redis+ssl"}
    return RedisConnInfo(host=host, port=port, password=password, db=db, ssl=ssl)


class RedisClient:
    def __init__(self, *, host: str, port: int = 6379, password: str = "", db: int = 0, timeout_sec: float = 3.0):
        self.host = str(host)
        self.port = int(port)
        self.password = str(password or "")
        self.db = int(db or 0)
        self.timeout_sec = float(timeout_sec or 3.0)
        self._sock: socket.socket | None = None

    def connect(self) -> None:
        if self._sock is not None:
            return
        s = socket.create_connection((self.host, self.port), timeout=self.timeout_sec)
        s.settimeout(self.timeout_sec)
        self._sock = s
        if self.password:
            self.execute("AUTH", self.password)
        if self.db:
            self.execute("SELECT", str(int(self.db)))

    def close(self) -> None:
        s = self._sock
        self._sock = None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

    def execute(self, *parts: Any) -> Any:
        if self._sock is None:
            self.connect()
        assert self._sock is not None
        payload = _build_cmd(list(parts))
        self._sock.sendall(payload)
        return _parse_resp(self._sock)

    def set(self, key: str, value: str) -> None:
        self.execute("SET", key, value)

    def rpush(self, key: str, value: str) -> int:
        return int(self.execute("RPUSH", key, value) or 0)

    def ltrim(self, key: str, start: int, end: int) -> None:
        self.execute("LTRIM", key, str(int(start)), str(int(end)))

    def ping(self) -> bool:
        try:
            resp = self.execute("PING")
        except Exception:
            return False
        return str(resp or "").strip().upper() == "PONG"

    def __enter__(self) -> "RedisClient":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

