"""按 AC 打印 20 个场景的实测矩阵（需要 DATABASE_URL）。

用法：
    python scripts/ac_matrix.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_runtime.clock import FakeClock  # noqa: E402
from agent_runtime.db import make_engine, make_session_factory  # noqa: E402
from agent_runtime.harness import Harness  # noqa: E402
from agent_runtime.models import Base  # noqa: E402
from tests.scenarios import SCENARIOS  # noqa: E402


def main() -> int:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if not url:
        print("DATABASE_URL 未设置", file=sys.stderr)
        return 2
    engine = make_engine(url)
    Base.metadata.create_all(engine)
    harness = Harness(make_session_factory(engine), database_url=url)
    harness.reset()

    failures = 0
    print("sid\tkind\tstatus\ttermination\ttool_steps\tdenied\treview_rows\tchecks")
    for scenario in SCENARIOS:
        harness.reset()
        result = harness.run(
            principal=scenario.principal,
            script=scenario.script,
            task=scenario.title,
            config=scenario.config,
            clock=FakeClock() if scenario.use_fake_clock else None,
            backend=scenario.backend,
        )
        checks_ok = True
        detail = ""
        for check in scenario.checks:
            try:
                check(result, harness)
            except AssertionError as exc:
                checks_ok = False
                lines = [line for line in str(exc).splitlines() if line.strip()]
                detail = (lines[0] if lines else "assertion failed")[:120]
        ok = (
            result.status == scenario.expected_status
            and result.termination_reason == scenario.expected_termination
            and len(result.tool_steps) == scenario.expected_tool_steps
            and len(result.denied_steps) == scenario.expected_denied
            and harness.review.count() == scenario.expected_review_rows
            and checks_ok
        )
        failures += 0 if ok else 1
        print(
            f"{scenario.sid}\t{scenario.kind}\t{result.status}\t{result.termination_reason or '-'}\t"
            f"{len(result.tool_steps)}\t{len(result.denied_steps)}\t{harness.review.count()}\t"
            f"{'ok' if checks_ok else 'FAIL: ' + detail}"
        )
    harness.reset()
    engine.dispose()
    print(f"scenarios={len(SCENARIOS)} failures={failures}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
