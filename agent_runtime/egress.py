"""运行期出网守卫。

运行期间把标准库的几条外发通路（socket.connect、socket.create_connection、
urllib.request.urlopen、http.client.HTTPConnection.connect）改成"先记账再拒绝"：
除显式放行的内部依赖端点（数据库）外，任何外发尝试都会被记录并抛 EgressBlocked，
不会产生真实流量。Mock 模式下整段运行零尝试，测试据此断言"没有任何外发调用"。

requests / httpx 属于可选挂载：装了才挂（find_spec 判定，不新增依赖），
挂上的每个属性都连同原函数存进 _originals，uninstall() 逐个赋回。
"""
from __future__ import annotations

import http.client
import importlib
import importlib.util
import socket
import sys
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


def _request_url(request: object) -> object:
    """requests.PreparedRequest / httpx.Request 都带 url，取出来交给 _split_url。"""
    url = getattr(request, "url", request)
    return str(url) if url is not None else ""


# 可选挂载表：(标签, 模块, 类, 方法, URL 在位置参数中的下标, 是否协程)
_OPTIONAL_HOOKS = (
    ("requests.Session.request", "requests.sessions", "Session", "request", 2, False),
    ("requests.Session.send", "requests.sessions", "Session", "send", 1, False),
    ("httpx.Client.send", "httpx", "Client", "send", 1, False),
    ("httpx.AsyncClient.send", "httpx", "AsyncClient", "send", 1, True),
)


def _resolve_hook(module_name: str, class_name: str, method_name: str) -> tuple[object, object] | None:
    """装了该库才返回 (宿主类, 原方法)；没装返回 None，不新增任何依赖。"""
    module = sys.modules.get(module_name)
    if module is None:
        try:
            if importlib.util.find_spec(module_name) is None:
                return None
            module = importlib.import_module(module_name)
        except (ImportError, ValueError):
            return None
    owner = getattr(module, class_name, None)
    original = getattr(owner, method_name, None) if owner is not None else None
    if original is None:
        return None
    return owner, original


def _sync_hook(guard: "EgressGuard", kind: str, original: object, index: int):  # type: ignore[no-untyped-def]
    """同步客户端：先 _check 再调原函数，被拒时不产生任何流量。"""

    def hooked(*args, **kwargs):  # type: ignore[no-untyped-def]
        guard._check(kind, guard._split_url(_hook_target(args, kwargs, index)))
        return original(*args, **kwargs)  # type: ignore[operator]

    return hooked


def _async_hook(guard: "EgressGuard", kind: str, original: object, index: int):  # type: ignore[no-untyped-def]
    """httpx.AsyncClient.send 是协程：用 async 包装保持 await 语义。"""

    async def hooked(*args, **kwargs):  # type: ignore[no-untyped-def]
        guard._check(kind, guard._split_url(_hook_target(args, kwargs, index)))
        return await original(*args, **kwargs)  # type: ignore[misc]

    return hooked


def _hook_target(args: tuple[object, ...], kwargs: dict[str, object], index: int) -> object:
    """被包装方法既可能位置传参也可能关键字传参（url= / request=），两种都取到。"""
    if len(args) > index:
        return _request_url(args[index])
    for name in ("request", "url"):
        if name in kwargs:
            return _request_url(kwargs[name])
    return ""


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
        self._originals: dict[str, tuple[object, str, object]] = {}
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
        originals: dict[str, tuple[object, str, object]] = {}

        def bind(label: str, owner: object, attr: str, wrapper: object) -> None:
            """挂载前先把 (宿主, 属性名, 原函数) 存下来，uninstall() 照此逐个赋回。"""
            originals[label] = (owner, attr, getattr(owner, attr))
            setattr(owner, attr, wrapper)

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

        bind("socket.connect", socket.socket, "connect", socket_connect)
        bind("socket.create_connection", socket, "create_connection", create_connection)
        bind("urllib.request.urlopen", urllib.request, "urlopen", urlopen)
        bind("http.client.HTTPConnection.connect", http.client.HTTPConnection, "connect", http_connect)

        for label, module_name, class_name, method_name, index, is_async in _OPTIONAL_HOOKS:
            resolved = _resolve_hook(module_name, class_name, method_name)
            if resolved is None:
                continue  # 该库没装：不挂载、不记账，依赖集保持不变
            owner, original = resolved
            factory = _async_hook if is_async else _sync_hook
            bind(label, owner, method_name, factory(guard, label, original, index))

        self._originals = originals
        self._installed = True
        return self

    def uninstall(self) -> None:
        if not self._installed:
            return
        # 逐个赋回：标准库四个入口 + 已挂载的 requests/httpx 可选入口，一个不留
        for owner, attr, original in self._originals.values():
            setattr(owner, attr, original)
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
