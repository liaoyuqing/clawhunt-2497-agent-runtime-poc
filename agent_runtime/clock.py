"""可注入时钟：真实运行用单调时钟，场景测试用可推进的假时钟。"""
from __future__ import annotations

import time
from typing import Protocol


class Clock(Protocol):
    def now(self) -> float: ...

    def advance(self, seconds: float) -> None: ...


class RealClock:
    """单调时钟；advance 只用于脚本化慢场景，真实时钟直接忽略。"""

    def now(self) -> float:
        return time.monotonic()

    def advance(self, seconds: float) -> None:
        return None


class FakeClock:
    """确定性时钟：now 只在 advance 时前进，超时场景因此可复现。"""

    def __init__(self, start: float = 1000.0) -> None:
        self._value = float(start)

    def now(self) -> float:
        return self._value

    def advance(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("advance 不接受负值")
        self._value += float(seconds)


__all__ = ["Clock", "FakeClock", "RealClock"]
