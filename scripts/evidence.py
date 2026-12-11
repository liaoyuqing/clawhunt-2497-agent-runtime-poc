"""重新生成 docs/checks 下的原始证据日志（含离线自检）。

用法（仓库根目录）：
    set DATABASE_URL=postgresql+psycopg://postgres@<db-host>:5432/agent_runtime_poc
    .venv\\Scripts\\python -m scripts.evidence

每个日志都记录完整命令、真实输出与退出码，不做任何人工修饰。

日志默认写成 docs/checks/<名字>.log；设置 EVIDENCE_ROUND=<轮次> 时再额外留一份带轮次后缀的副本。
可选挂载探针用 OPTIONAL_PROBE_PYTHON 指定的解释器跑；不指定则用当前解释器。
"""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKS = ROOT / "docs" / "checks"
ROUND = os.environ.get("EVIDENCE_ROUND", "").strip()


def _run(args: list[str], *, env: dict[str, str], python: str | None = None) -> str:
    completed = subprocess.run(
        [python or sys.executable, *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
    )
    body = (completed.stdout or "") + (completed.stderr or "")
    interpreter = "python" if python is None else Path(python).name
    return f"$ {interpreter} {' '.join(args)}\n{body.rstrip()}\nexit_code={completed.returncode}\n"


def _run_cmd(args: list[str], *, env: dict[str, str]) -> str:
    """跑任意可执行文件（不套 python 前缀），记录命令、原始输出与退出码。"""
    completed = subprocess.run(
        args,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
    )
    body = (completed.stdout or "") + (completed.stderr or "")
    return f"$ {' '.join(args)}\n{body.rstrip()}\nexit_code={completed.returncode}\n"

def _log(name: str, header: str, body: str) -> None:
    payload = f"{header}\n{body}"
    (CHECKS / f"{name}.log").write_text(payload, encoding="utf-8", newline="\n")
    if ROUND:
        (CHECKS / f"{name}-{ROUND}.log").write_text(payload, encoding="utf-8", newline="\n")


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
        "        columns = [c['name'] for c in inspector.get_columns(name)]\n"
        "        print(name + '_columns=' + str(len(columns)))\n"
        "        print(name + '_column_names=' + ','.join(columns))\n"
    )
    parts = [
        _run(["-m", "alembic", "upgrade", "head"], env=scratch_env),
        _run(["-m", "alembic", "current"], env=scratch_env),
        _run(["-c", inspect_code], env=scratch_env),
        _run(["-m", "alembic", "downgrade", "base"], env=scratch_env),
        _run(["-c", inspect_code], env=scratch_env),
        _run(["-m", "alembic", "upgrade", "head"], env=scratch_env),
        _run(["-c", inspect_code], env=scratch_env),
    ]
    return "\n".join(parts)


def _pytest_scenarios(env: dict[str, str]) -> str:
    """20 个场景由 pytest 参数化驱动：先列用例 id，再跑结果。"""
    return "\n".join([
        _run(["-m", "pytest", "tests/test_scenarios.py", "--collect-only", "-q"], env=env),
        _run(["-m", "pytest", "tests/test_scenarios.py", "-q"], env=env),
    ])


def _audit_reverse_case(env: dict[str, str]) -> str:
    """反向取证：故意放一个违规文件，证明门禁会变红（不是一句文档声明）。

    在临时目录里造 scripts/bad.py（os.system）与 tests/test_leak.py（socket），
    再用同一份审计脚本扫这个目录：期望 exit 1 + VIOLATION 明细。
    """
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "scripts").mkdir(parents=True, exist_ok=True)
        (root / "tests").mkdir(parents=True, exist_ok=True)
        (root / "scripts" / "bad.py").write_text(
            "import os\n\n\ndef boom():\n    os.system('curl example')\n",
            encoding="utf-8",
        )
        (root / "tests" / "test_leak.py").write_text("import socket\n", encoding="utf-8")
        (root / "scripts" / "shell_true.py").write_text(
            "import subprocess\n\nsubprocess.run('ls', shell=True)\n",
            encoding="utf-8",
        )
        return _run(["scripts/no_egress_audit.py", str(root)], env=env)


def _compose(env: dict[str, str]) -> str:
    """一键复现：docker compose 起 PostgreSQL 16，再在 compose 网络内跑全量测试。

    需要本机装有 Docker；宿主机端口可用 POSTGRES_PORT 覆盖。
    """
    compose_env = dict(env)
    compose_env.setdefault("POSTGRES_PORT", "5432")
    parts = [
        _run_cmd(["docker", "compose", "up", "-d", "--wait", "postgres"], env=compose_env),
        _run_cmd(["docker", "compose", "run", "--rm", "app"], env=compose_env),
    ]
    return "\n".join(parts)


def main() -> int:
    CHECKS.mkdir(parents=True, exist_ok=True)
    env = _base_env()

    _log("pytest", "# 全量测试（20 个场景 + 边界 + 迁移 + 出网守卫还原/并发记账）", _run(["-m", "pytest", "-q"], env=env))
    _log("pytest-scenarios", "# 20 个场景由 pytest 参数化驱动（用例 id 列表 + 结果）", _pytest_scenarios(env))
    _log("ac-matrix", "# 20 个场景逐条复跑（独立脚本，不依赖 pytest 断言）", _run(["-m", "scripts.ac_matrix"], env=env))
    _log("alembic-cli", "# alembic 迁移证据（临时库）", _alembic(env))

    demo_parts: list[str] = []
    for demo in ("draft", "max_steps", "injection"):
        demo_parts.append(_run(["-m", "agent_runtime.cli", "--demo", demo], env=env))
    _log("cli-demo", "# 三个演示：草稿入队 / 超步数终止 / 注入拒绝", "\n".join(demo_parts))

    offline_env = dict(env)
    offline_env.pop("DATABASE_URL", None)
    _log(
        "selftest",
        "# 离线自检：SQLite 内存库，不连数据库、不联网（任意装有 SQLAlchemy 的 Python 3.11+ 可跑）",
        _run(["scripts/selftest.py"], env=offline_env),
    )

    _log(
        "no-egress-audit",
        "# 零外发静态门禁：ast 扫描 agent_runtime/、scripts/ 与 tests/，出现网络/子进程符号即 exit 1；"
        "豁免精确到「文件 + 符号」，子进程一律要求 shell=False",
        _run(["scripts/no_egress_audit.py"], env=offline_env),
    )
    _log(
        "no-egress-audit-reverse",
        "# 反向取证：同样的门禁对违规样例必须变红（os.system / socket / subprocess(shell=True)）",
        _audit_reverse_case(offline_env),
    )

    if os.environ.get("COMPOSE_EVIDENCE", "").strip() == "1":
        _log(
            "docker-compose",
            "# 一键复现：docker compose up -d --wait postgres + docker compose run --rm app",
            _compose(env),
        )
    probe_python = os.environ.get("OPTIONAL_PROBE_PYTHON", "").strip()
    if probe_python:
        probe_env = dict(offline_env)
        probe_env["PYTHONPATH"] = str(ROOT)
        _log(
            "egress-optional",
            "# 可选挂载真机取证：在装有 requests/httpx 的解释器上验证拦截与还原（POC 依赖集不含这两个库）",
            _run(["scripts/egress_optional_probe.py"], env=probe_env, python=probe_python),
        )
    print("evidence logs written:", ", ".join(sorted(p.name for p in CHECKS.glob("*.log"))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
