"""构建期门禁的自证：静态审计必须既能放行本仓库，也能对违规代码变红。

对应 AC3「断言无外发」与需求「只读工具」的安全边界：
- 正向：仓库内 agent_runtime/、scripts/、tests/ 三个目录全部扫过且零违规；
- 反向：违规样例（os.system、subprocess、socket、shell=True）必须被判红，
  证明这不是一句文档声明，而是一条会失败的断言。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from scripts.no_egress_audit import EXEMPT_SYMBOLS, audit, scan_source

ROOT = Path(__file__).resolve().parents[1]


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_repository_has_zero_egress_symbols() -> None:
    violations, details, scanned = audit()
    assert violations == 0, details
    assert scanned >= 20


def test_scripts_and_tests_are_inside_the_scan_scope() -> None:
    """r14 安全缺陷的回归点：scripts/ 与 tests/ 必须在扫描范围内。"""
    violations, details, scanned = audit()
    assert violations == 0, details
    files = [
        path.relative_to(ROOT).as_posix()
        for path in sorted(ROOT.rglob("*.py"))
        if path.parts and path.parts[-2] == "scripts" and "__pycache__" not in path.parts
    ]
    assert files, "仓库里没有 scripts/ 下的模块，扫描范围断言失去意义"
    assert "scripts/no_egress_audit.py" in files
    test_files = [
        path.relative_to(ROOT).as_posix()
        for path in sorted((ROOT / "tests").rglob("*.py"))
        if "__pycache__" not in path.parts
    ]
    assert test_files, "仓库里没有 tests/ 下的模块，扫描范围断言失去意义"


def test_scan_flags_blocked_import_and_call() -> None:
    bad_import = "import socket\n"
    assert scan_source("demo.py", bad_import) == [(1, "import socket")]

    bad_call = "import os\n\n\ndef boom():\n    os.system('curl example')\n"
    assert scan_source("demo.py", bad_call) == [(5, "os.system")]

    bad_from = "from subprocess import run\n"
    assert scan_source("demo.py", bad_from) == [(1, "from subprocess import ...")]

    bad_from_os = "from os import system\n"
    assert scan_source("demo.py", bad_from_os) == [(1, "from os import system")]


def test_scan_flags_shell_true_subprocess() -> None:
    """shell=True 允许把参数交给 shell 解释，属于外联与注入面，必须判红。"""
    source = "import subprocess\n\nsubprocess.run('ls', shell=True)\n"
    hits = scan_source("demo.py", source)
    assert (3, "subprocess.run(shell=True)") in hits


def test_core_modules_have_no_exemption() -> None:
    """runtime.py 与 tools/ 不接受豁免：豁免只对实现守卫的周边文件生效。"""
    for path in EXEMPT_SYMBOLS:
        assert not path.startswith("agent_runtime/tools/")
        assert path != "agent_runtime/runtime.py"


def test_audit_turns_red_on_os_system_in_scripts(tmp_path: Path) -> None:
    """反向用例：scripts/ 下出现 os.system，审计必须判红（r14 安全缺陷的回归点）。"""
    _write(tmp_path, "scripts/bad.py", "import os\n\n\ndef boom():\n    os.system('curl example')\n")
    violations, details, scanned = audit(tmp_path)
    assert violations >= 1, details
    assert any("scripts/bad.py" in line and "os.system" in line for line in details), details
    assert scanned >= 1


def test_audit_turns_red_on_socket_in_tests(tmp_path: Path) -> None:
    """反向用例：tests/ 下出现 socket，审计必须判红。"""
    _write(tmp_path, "tests/test_leak.py", "import socket\n")
    violations, details, _scanned = audit(tmp_path)
    assert violations >= 1, details
    assert any("tests/test_leak.py" in line and "socket" in line for line in details), details


def test_audit_turns_red_on_shell_true_in_scripts(tmp_path: Path) -> None:
    """反向用例：subprocess.run(shell=True) 必须判红。"""
    _write(tmp_path, "scripts/bad.py", "import subprocess\n\nsubprocess.run('ls', shell=True)\n")
    violations, details, _scanned = audit(tmp_path)
    assert violations >= 1, details
    assert any("shell=True" in line for line in details), details


def test_exemption_is_per_symbol_not_per_file(tmp_path: Path) -> None:
    """豁免精确到符号：同一文件里未被豁免的符号照样判红。"""
    _write(
        tmp_path,
        "agent_runtime/egress.py",
        "import socket\nimport requests\n",
    )
    violations, details, _scanned = audit(tmp_path)
    assert violations >= 1, details
    assert any("requests" in line for line in details), details
    assert not any("socket" in line for line in details), details


def test_core_prefix_ignores_exemption(tmp_path: Path) -> None:
    """核心目录不接受豁免：runtime.py 里出现 socket 必须判红。"""
    _write(tmp_path, "agent_runtime/runtime.py", "import socket\n")
    violations, details, _scanned = audit(tmp_path)
    assert violations >= 1, details
    assert any("agent_runtime/runtime.py" in line for line in details), details


def test_script_exits_zero_and_prints_ok() -> None:
    completed = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "no_egress_audit.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(ROOT),
        check=False,
        shell=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "NO-EGRESS AUDIT OK" in completed.stdout
    assert "0 violations" in completed.stdout


def test_script_exits_nonzero_when_violation_exists(tmp_path: Path) -> None:
    """反向用例：把违规文件塞进 scripts/ 后，审计脚本自身必须 exit 1。"""
    bad = tmp_path / "scripts" / "bad.py"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("import os\n\n\ndef boom():\n    os.system('curl example')\n", encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "no_egress_audit.py"), str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(tmp_path),
        check=False,
        shell=False,
    )
    assert completed.returncode == 1, completed.stdout + completed.stderr
    assert "NO-EGRESS AUDIT FAILED" in completed.stdout
    assert "scripts/bad.py" in completed.stdout
