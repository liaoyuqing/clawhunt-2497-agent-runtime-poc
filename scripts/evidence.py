"""重新生成 docs/checks 下的原始证据日志（含离线自检）。

用法（仓库根目录）：
    set DATABASE_URL=postgresql+psycopg://postgres@<db-host>:5432/agent_runtime_poc
    .venv\\Scripts\\python -m scripts.evidence

每个日志都记录完整命令、真实输出与退出码，不做任何人工修饰。
"""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKS = ROOT / "docs" / "checks"


def _run(args: list[str], *, env: dict[str, str]) -> str:
    completed = subprocess.run(
        [sys.executable, *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    body = (completed.stdout or "") + (completed.stderr or "")
    return f"$ python {' '.join(args)}\n{body.rstrip()}\nexit_code={completed.returncode}\n"


def _base_env() -> dict[str, str]:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("DATABASE_URL 未设置")
    env = dict(os.environ)
    env["DATABASE_URL"] = url
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _scratch_database(env: dict[str, str], prefix: str) -> str:
    import psycopg

    base = env["DATABASE_URL"].split("/")[-1]
    name = f"{prefix}_{uuid.uuid4().hex[:8]}"
    admin_dsn = env["DATABASE_URL"].replace(f"/{base}", "/postgres").replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    return env["DATABASE_URL"].replace(f"/{base}", f"/{name}")


def _alembic(env: dict[str, str]) -> str:
    scratch_url = _scratch_database(env, "agent_runtime_mig")
    scratch_env = dict(env, DATABASE_URL=scratch_url)
    inspect_code = (
        "from sqlalchemy import create_engine, inspect\n"
        "import os\n"
        "engine = create_engine(os.environ['DATABASE_URL'])\n"
        "inspector = inspect(engine)\n"
        "tables = sorted(inspector.get_table_names())\n"
        "print('tables=' + ','.join(tables))\n"
        "for name in ('agent_run', 'agent_run_step', 'review_queue'):\n"
        "    if name in tables:\n"
        "        print(name + '_columns=' + str(len(inspector.get_columns(name))))\n"
    )
    parts = [
        "# alembic 迁移证据（临时库）",
        _run(["-m", "alembic", "upgrade", "head"], env=scratch_env),
        _run(["-m", "alembic", "current"], env=scratch_env),
        _run(["-c", inspect_code], env=scratch_env),
        _run(["-m", "alembic", "downgrade", "base"], env=scratch_env),
        _run(["-c", inspect_code], env=scratch_env),
    ]
    return "\n".join(parts)


def main() -> int:
    CHECKS.mkdir(parents=True, exist_ok=True)
    env = _base_env()

    (CHECKS / "pytest.log").write_text(
        "# 全量测试（20 个场景 + 边界 + 迁移）\n" + _run(["-m", "pytest", "-q"], env=env),
        encoding="utf-8",
        newline="\n",
    )
    (CHECKS / "ac-matrix.log").write_text(
        "# 20 个场景逐条复跑（独立脚本，不依赖 pytest 断言）\n" + _run(["-m", "scripts.ac_matrix"], env=env),
        encoding="utf-8",
        newline="\n",
    )

    (CHECKS / "alembic-cli.log").write_text(
        _alembic(env), encoding="utf-8", newline="\n"
    )

    demo_parts = ["# 三个演示：草稿入队 / 超步数终止 / 注入拒绝"]
    for demo in ("draft", "max_steps", "injection"):
        demo_parts.append(_run(["-m", "agent_runtime.cli", "--demo", demo], env=env))
    (CHECKS / "cli-demo.log").write_text("\n".join(demo_parts), encoding="utf-8", newline="\n")

    offline_env = dict(env)
    offline_env.pop("DATABASE_URL", None)
    (CHECKS / "selftest.log").write_text(
        "# 离线自检：SQLite 内存库，不连数据库、不联网（任意装有 SQLAlchemy 的 Python 3.11+ 可跑）\n"
        + _run(["scripts/selftest.py"], env=offline_env),
        encoding="utf-8",
        newline="\n",
    )
    print("evidence logs written:", ", ".join(sorted(p.name for p in CHECKS.glob("*.log"))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
