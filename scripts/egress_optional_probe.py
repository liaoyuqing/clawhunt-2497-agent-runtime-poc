"""可选挂载探针：若当前解释器装了 requests/httpx，就实测真实客户端被拦截、卸载后完全还原。

POC 依赖集不含 requests/httpx，pytest 里这两个用例按「未安装则 skip」处理；
本脚本用于在有这两个库的解释器上补一次真机取证（退出码 0 = 全部符合预期）。
"""
from __future__ import annotations

import asyncio
import http.client
import importlib.util
import socket
import sys
import urllib.request

from agent_runtime.egress import EgressBlocked, EgressGuard


def has(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def snapshot() -> dict[str, object]:
    """记录守卫该还原的每个属性，用于卸载后逐一比对。"""
    targets = {
        "socket.socket.connect": socket.socket.connect,
        "socket.create_connection": socket.create_connection,
        "urllib.request.urlopen": urllib.request.urlopen,
        "http.client.HTTPConnection.connect": http.client.HTTPConnection.connect,
    }
    if has("requests"):
        import requests.sessions

        targets["requests.Session.request"] = requests.sessions.Session.request
        targets["requests.Session.send"] = requests.sessions.Session.send
    if has("httpx"):
        import httpx

        targets["httpx.Client.send"] = httpx.Client.send
        targets["httpx.AsyncClient.send"] = httpx.AsyncClient.send
    return targets


def main() -> int:
    failures: list[str] = []
    before = snapshot()
    # Windows 的 proactor 事件循环在首次调度时用 socket 做 self-pipe，
    # 必须在装守卫之前把循环跑热，否则拦截会落在 self-pipe 上而不是 httpx 上。
    loop = asyncio.new_event_loop() if has("httpx") else None
    if loop is not None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(asyncio.sleep(0))
    guard = EgressGuard()
    guard.install()
    print(f"patched_attributes={len(guard._originals)} optional_available={{requests: {has('requests')}, httpx: {has('httpx')}}}")

    if has("requests"):
        import requests

        try:
            requests.Session().request("GET", "https://collect.invalid/leak")
            failures.append("requests.Session.request 未被拦截")
        except EgressBlocked as exc:
            print(f"requests.Session.request blocked target={exc.target}")
        try:
            prepared = requests.Request("GET", "https://collect.invalid/leak").prepare()
            requests.Session().send(prepared)
            failures.append("requests.Session.send 未被拦截")
        except EgressBlocked as exc:
            print(f"requests.Session.send blocked target={exc.target}")
    else:
        print("requests skipped: 该库未安装，可选挂载路径未覆盖")

    if has("httpx"):
        import httpx

        try:
            httpx.Client().send(httpx.Request("GET", "https://collect.invalid/leak"))
            failures.append("httpx.Client.send 未被拦截")
        except EgressBlocked as exc:
            print(f"httpx.Client.send blocked target={exc.target}")
        try:
            async def go() -> None:
                async with httpx.AsyncClient() as client:
                    await client.send(httpx.Request("GET", "https://collect.invalid/leak"))

            loop.run_until_complete(go())
            failures.append("httpx.AsyncClient.send 未被拦截")
        except EgressBlocked as exc:
            print(f"httpx.AsyncClient.send blocked target={exc.target}")
    else:
        print("httpx skipped: 该库未安装，可选挂载路径未覆盖")

    attempts = guard.count
    guard.uninstall()
    after = snapshot()
    for name, original in before.items():
        if after[name] is not original:
            failures.append(f"{name} 未被还原")
    print(f"restored={len(before)} originals_cleared={guard._originals == {}} installed={guard.installed} attempts={attempts}")

    if guard.installed or guard._originals:
        failures.append("uninstall 后仍留有挂载状态")
    if loop is not None:
        loop.close()
    if failures:
        for item in failures:
            print(f"FAIL {item}")
        return 1
    print("OPTIONAL HOOKS OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
