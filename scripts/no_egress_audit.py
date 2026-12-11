"""构建期门禁：静态扫描交付代码，出现任何网络/子进程符号即失败。

这是一个可执行的断言，不是文档声明：
1. 用标准库 ast 遍历 agent_runtime/、scripts/ 与 tests/ 下全部 .py；
2. 收集 Import / ImportFrom 的模块名与 Call 的限定名（如 os.system）；
3. 命中黑名单即打印 "文件:行号 符号" 并以 exit 1 结束；
4. 豁免精确到「文件 + 具体符号」，不再整文件放行：
   一个文件要豁免 socket 就只豁免 socket，同文件的 requests 照样红；
5. 核心目录（runtime.py、tools/）不接受任何豁免。

子进程另有两条硬规则：
- os.system / os.popen（含 from os import system/popen）一律禁止；
- subprocess 一律要求 shell=False，shell=True 直接算违规。

成功的末行是 NO-EGRESS AUDIT OK (scanned N modules, 0 violations)。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRS = ("agent_runtime", "scripts", "tests")

# 模块根名：import x / from x import y 命中即算违规
BLOCKED_MODULES = frozenset(
    {
        "socket",
        "ssl",
        "urllib",
        "http",
        "requests",
        "httpx",
        "aiohttp",
        "subprocess",
        "ftplib",
        "smtplib",
        "telnetlib",
        "xmlrpc",
        "asyncio",
    }
)
BLOCKED_CALLS = frozenset(
    {
        ("os", "system"),
        ("os", "popen"),
        ("asyncio", "open_connection"),
        ("asyncio", "create_connection"),
    }
)

# from os import system / popen：等价于 os.system / os.popen，同样禁止
BLOCKED_FROM_OS = frozenset({"system", "popen"})

# 子进程函数：允许使用，但必须 shell=False
SUBPROCESS_CALLS = frozenset(
    {
        "run",
        "Popen",
        "call",
        "check_call",
        "check_output",
    }
)

# 核心目录：这些文件一旦命中，豁免不生效，直接失败
CORE_PREFIXES = ("agent_runtime/runtime.py", "agent_runtime/tools/")
# 允许的例外：文件 -> {命中符号: 理由}。
# 精确到符号：同一个文件里没列出的网络/子进程符号照样判违规。
EXEMPT_SYMBOLS: dict[str, dict[str, str]] = {
    "agent_runtime/egress.py": {
        "socket": "守卫自身的实现，必须挂钩 socket 才能拦截",
        "http.client": "守卫自身的实现，必须挂钩 http.client 才能拦截",
        "urllib.parse": "守卫解析出网目标 URL 时使用",
        "urllib.request": "守卫自身的实现，必须挂钩 urllib.request 才能拦截",
    },
    "agent_runtime/llm/gateway.py": {
        "urllib.request": "私有网关适配器，仅 AGENT_LLM_MODE=gateway 时构造",
    },
    "scripts/selftest.py": {
        "urllib.request": "自检故意发起一次外发，用来证明守卫会拦下并记账（目标为保留域 .invalid）",
    },
    "scripts/egress_optional_probe.py": {
        "asyncio": "可选钩子探针：验证 requests/httpx 的可选挂载与还原",
        "http.client": "可选钩子探针：验证 http.client 的挂载与还原",
        "socket": "可选钩子探针：验证 socket 的挂载与还原",
        "urllib.request": "可选钩子探针：验证 urllib.request 的挂载与还原",
        "requests.sessions": "可选钩子探针：验证 requests 的可选挂载与还原",
        "requests": "可选钩子探针：验证 requests 的可选挂载与还原",
        "httpx": "可选钩子探针：验证 httpx 的可选挂载与还原",
    },
    "scripts/evidence.py": {
        "subprocess": "只跑本地命令（pytest / alembic / docker compose），一律 shell=False，不外联",
        "subprocess.run": "只跑本地命令（pytest / alembic / docker compose），一律 shell=False，不外联",
    },
    "tests/test_egress.py": {
        "http.client": "用例需要真实构造 http.client 连接才能验证拦截与还原",
        "socket": "用例需要真实构造 socket 连接才能验证拦截与还原",
        "urllib.error": "用例需要真实 urllib 异常才能验证拦截路径",
        "urllib.request": "用例需要真实 urllib 请求才能验证拦截路径",
        "requests": "可选挂载用例：装了 requests 才验证其拦截与还原",
        "httpx": "可选挂载用例：装了 httpx 才验证其拦截与还原",
    },
    "tests/test_gateway.py": {
        "urllib.request": "用例需要构造本地假网关请求来验证网关适配器",
    },
    "tests/test_no_egress_audit.py": {
        "subprocess": "用例需要以子进程跑审计脚本本身（本地命令，shell=False）",
        "subprocess.run": "用例需要以子进程跑审计脚本本身（本地命令，shell=False）",
    },
}


def _module_root(name: str | None) -> str:
    return (name or "").split(".")[0]


def _call_name(node: ast.Call) -> tuple[str, ...]:
    parts: list[str] = []
    cursor: ast.AST = node.func
    while isinstance(cursor, ast.Attribute):
        parts.append(cursor.attr)
        cursor = cursor.value
    if isinstance(cursor, ast.Name):
        parts.append(cursor.id)
    return tuple(reversed(parts))


def _shell_true(node: ast.Call) -> bool:
    for keyword in node.keywords:
        if keyword.arg == "shell" and isinstance(keyword.value, ast.Constant):
            return bool(keyword.value.value)
    return False

def scan_source(rel_path: str, text: str) -> list[tuple[int, str]]:
    """返回 [(行号, 符号)]；空列表表示该文件没有网络/子进程符号。

    符号格式：
    - "import socket"
    - "from urllib.request import ..."
    - "os.system" / "subprocess.run"
    - "subprocess.run(shell=True)"：子进程带 shell=True，一律违规
    """
    tree = ast.parse(text, filename=rel_path)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _module_root(alias.name) in BLOCKED_MODULES:
                    hits.append((node.lineno, "import " + alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module == "os":
                for alias in node.names:
                    if alias.name in BLOCKED_FROM_OS:
                        hits.append((node.lineno, "from os import " + alias.name))
            elif node.level == 0 and _module_root(node.module) in BLOCKED_MODULES:
                hits.append((node.lineno, "from " + str(node.module) + " import ..."))
        elif isinstance(node, ast.Call):
            name = _call_name(node)
            if len(name) >= 2 and name[:2] in BLOCKED_CALLS:
                hits.append((node.lineno, ".".join(name)))
            elif len(name) >= 2 and name[0] == "subprocess" and name[1] in SUBPROCESS_CALLS:
                if _shell_true(node):
                    hits.append((node.lineno, "subprocess." + name[1] + "(shell=True)"))
                else:
                    hits.append((node.lineno, "subprocess." + name[1]))
    return hits


def exemption_key(symbol: str) -> str:
    """命中符号 -> 豁免键（与 EXEMPT_SYMBOLS 的键一致）。"""
    if symbol.startswith("import "):
        return symbol[len("import ") :]
    if symbol.startswith("from "):
        return symbol.split(" import", 1)[0][len("from ") :]
    return symbol


def _iter_files(base: Path) -> list[Path]:
    files: list[Path] = []
    for folder in SCAN_DIRS:
        folder_path = base / folder
        if not folder_path.is_dir():
            continue
        for path in sorted(folder_path.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            files.append(path)
    return files


def audit(base: Path | None = None) -> tuple[int, list[str], int]:
    """返回 (违规数, 违规明细行, 扫描模块数)。

    base 默认是仓库根；传入临时目录可对任意代码树做同样的审计（反向用例用）。
    """
    root = Path(base) if base is not None else ROOT
    violations: list[str] = []
    files = _iter_files(root)
    for path in files:
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        hits = scan_source(rel, text)
        if not hits:
            continue
        is_core = any(rel == prefix or rel.startswith(prefix) for prefix in CORE_PREFIXES)
        allowed = EXEMPT_SYMBOLS.get(rel, {})
        for lineno, symbol in hits:
            if is_core:
                violations.append("%s:%d  %s" % (rel, lineno, symbol))
                continue
            if exemption_key(symbol) in allowed:
                continue
            violations.append("%s:%d  %s" % (rel, lineno, symbol))
    return len(violations), violations, len(files)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    base = Path(args[0]).resolve() if args else None
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    count, details, scanned = audit(base)
    for line in details:
        print("VIOLATION " + line)
    if count:
        print("NO-EGRESS AUDIT FAILED (%d violations in %d modules)" % (count, scanned))
        return 1
    for rel, symbols in sorted(EXEMPT_SYMBOLS.items()):
        for symbol, reason in sorted(symbols.items()):
            print("EXEMPT %s  %s  %s" % (rel, symbol, reason))
    print("NO-EGRESS AUDIT OK (scanned %d modules, 0 violations)" % scanned)
    return 0


if __name__ == "__main__":
    sys.exit(main())
