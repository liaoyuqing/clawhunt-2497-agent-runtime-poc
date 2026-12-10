"""运行期出网守卫。

运行期间把标准库的几条外发通路（socket.connect、socket.create_connection、
urllib.request.urlopen、http.client.HTTPConnection.connect）改成"先记账再拒绝"：
除显式放行的内部依赖端点（数据库）外，任何外发尝试都会被记录并抛 EgressBlocked，
不会产生真实流量。Mock 模式下整段运行零尝试，测试据此断言"没有任何外发调用"。
"""
from __future__ import annotations

import http.client
import socket
import threading
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterable, Iterator


class EgressBlocked(RuntimeError):
    """运行期出现了未经许可的外发尝试。"""

    def __init__(self, kind: str, target: str) -> None:
        super().__init__(f"egress blocked: {kind} -> {target}")
        self.kind = kind
        self.target = target


@dataclass(frozen=True)
class EgressAttempt:
    kind: str
    target: str


def _safe_target(target: object) -> str:
    return repr(target)[:120]


class EgressGuard:
    """可安装/卸载的出网拦截器。

    internal_endpoints 只放内部依赖（数据库）的 host/port；permit() 是显式放行窗口，
    仅私有模型网关适配器在演示模式下使用。
    """

    def __init__(self, internal_endpoints: Iterable[tuple[str, int]] | None = None) -> None:
        self._attempts: list[EgressAttempt] = []
        self._installed = False
        self._permits = 0
        self._lock = threading.RLock()
        self._originals: dict[str, object] = {}
        self._internal: set[tuple[str, int]] = set()
        for host, port in internal_endpoints or ():
            self._add_internal(host, port)

    @property
    def attempts(self) -> tuple[EgressAttempt, ...]:
        return tuple(self._attempts)

    @property
    def count(self) -> int:
        return len(self._attempts)

    @property
    def installed(self) -> bool:
        return self._installed

    @property
    def internal_endpoints(self) -> frozenset[tuple[str, int]]:
        return frozenset(self._internal)

    def _add_internal(self, host: object, port: object) -> None:
        name = str(host).strip().lower()
        if not name:
            return
        number = int(port)
        self._internal.add((name, number))
        try:
            for info in socket.getaddrinfo(name, number, type=socket.SOCK_STREAM):
                self._internal.add((str(info[4][0]).lower(), number))
        except OSError:
            return None
        return None

    @staticmethod
    def _split(address: object) -> tuple[str, int]:
        if isinstance(address, tuple) and len(address) >= 2:
            return str(address[0]).lower(), int(address[1])
        if isinstance(address, str):
            return address.lower(), 0
        host = getattr(address, "host", None)
        port = getattr(address, "port", 0)
        if host is not None:
            return str(host).lower(), int(port or 0)
        return _safe_target(address).lower(), 0

    @staticmethod
    def _split_url(url: object) -> tuple[str, int]:
        raw = url if isinstance(url, str) else getattr(url, "full_url", str(url))
        parts = urllib.parse.urlsplit(raw)
        host = (parts.hostname or "").lower()
        port = parts.port or (443 if parts.scheme == "https" else 80)
        return host, port

    def install(self) -> "EgressGuard":
        if self._installed:
            raise RuntimeError("EgressGuard 已经安装")
        guard = self

        original_socket_connect = socket.socket.connect
        original_create_connection = socket.create_connection
        original_urlopen = urllib.request.urlopen
        original_http_connect = http.client.HTTPConnection.connect

        def socket_connect(sock, address):  # type: ignore[no-untyped-def]
            guard._check("socket.connect", guard._split(address))
            return original_socket_connect(sock, address)

        def create_connection(address, *args, **kwargs):  # type: ignore[no-untyped-def]
            guard._check("socket.create_connection", guard._split(address))
            return original_create_connection(address, *args, **kwargs)

        def urlopen(url, *args, **kwargs):  # type: ignore[no-untyped-def]
            guard._check("urllib.request.urlopen", guard._split_url(url))
            return original_urlopen(url, *args, **kwargs)

        def http_connect(conn):  # type: ignore[no-untyped-def]
            guard._check("http.client.HTTPConnection.connect", (str(conn.host).lower(), int(conn.port)))
            return original_http_connect(conn)

        socket.socket.connect = socket_connect  # type: ignore[method-assign]
        socket.create_connection = create_connection  # type: ignore[assignment]
        urllib.request.urlopen = urlopen  # type: ignore[assignment]
        http.client.HTTPConnection.connect = http_connect  # type: ignore[method-assign]

        self._originals = {
            "socket.connect": original_socket_connect,
            "socket.create_connection": original_create_connection,
            "urllib.request.urlopen": original_urlopen,
            "http.client.HTTPConnection.connect": original_http_connect,
        }
        self._installed = True
        return self

    def uninstall(self) -> None:
        if not self._installed:
            return
        socket.socket.connect = self._originals["socket.connect"]  # type: ignore[method-assign]
        socket.create_connection = self._originals["socket.create_connection"]  # type: ignore[assignment]
        urllib.request.urlopen = self._originals["urllib.request.urlopen"]  # type: ignore[assignment]
        http.client.HTTPConnection.connect = self._originals[  # type: ignore[method-assign]
            "http.client.HTTPConnection.connect"
        ]
        self._originals = {}
        self._installed = False

    def __enter__(self) -> "EgressGuard":
        return self.install()

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[no-untyped-def]
        self.uninstall()

    @contextmanager
    def permit(self, reason: str) -> Iterator[None]:
        """显式放行窗口：仅私有模型网关适配器在演示模式下使用。"""
        with self._lock:
            self._permits += 1
        try:
            yield
        finally:
            with self._lock:
                self._permits -= 1

    def _check(self, kind: str, endpoint: tuple[str, int]) -> None:
        host, port = endpoint
        with self._lock:
            if self._permits > 0:
                return
            if (host, port) in self._internal:
                return
            if port == 0 and any(item_host == host for item_host, _ in self._internal):
                return
            target = f"{host}:{port}" if port else host
            self._attempts.append(EgressAttempt(kind=kind, target=target))
        raise EgressBlocked(kind, target)


__all__ = ["EgressAttempt", "EgressBlocked", "EgressGuard"]
