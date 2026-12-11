"""AC3 的结构性门禁：静态审计证明运行时代码里没有任何出网/子进程符号。"""
from __future__ import annotations

from scripts.no_egress_audit import EXEMPT, audit, scan_source


def test_repository_has_zero_egress_symbols() -> None:
    violations, details, scanned = audit()
    assert violations == 0, details
    assert scanned >= 20


def test_scan_flags_blocked_import_and_call() -> None:
    bad_import = "import socket\n"
    assert scan_source("demo.py", bad_import) == [(1, "import socket")]

    bad_call = "import os\n\n\ndef boom():\n    os.system('curl example')\n"
    assert scan_source("demo.py", bad_call) == [(5, "os.system")]

    bad_from = "from subprocess import run\n"
    assert scan_source("demo.py", bad_from) == [(1, "from subprocess import ...")]


def test_core_modules_have_no_exemption() -> None:
    """runtime.py 与 tools/ 不接受豁免：豁免只对实现守卫的周边文件生效。"""
    for path in EXEMPT:
        assert not path.startswith("agent_runtime/tools/")
        assert path != "agent_runtime/runtime.py"


def test_script_exits_zero_and_prints_ok() -> None:
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [sys.executable, str(root / "scripts" / "no_egress_audit.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(root),
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "NO-EGRESS AUDIT OK" in completed.stdout
    assert "0 violations" in completed.stdout