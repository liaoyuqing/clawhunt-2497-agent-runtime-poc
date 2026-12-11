"""构建期门禁：静态扫描运行时代码，出现任何网络/子进程符号即失败。

这是一个可执行的断言，不是文档声明：
1. 用标准库 ast 遍历 agent_runtime/ 与 scripts/ 下全部 .py；
2. 收集 Import / ImportFrom 的模块名与 Call 的限定名（如 os.system）；
3. 命中黑名单即打印 `文件:行号 符号` 并以 exit 1 结束；
4. 核心目录（runtime.py、tools/）不允许任何豁免，其它文件的豁免必须写明理由。

成功的末行是 `NO-EGRESS AUDIT OK (scanned N modules, 0 violations)`。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRS = ("agent_runtime", "scripts")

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

# 核心目录：这些文件一旦命中，豁免不生效，直接失败
CORE_PREFIXES = ("agent_runtime/runtime.py", "agent_runtime/tools/")

# 允许的例外：路径 -> 理由（会打印出来，供评审核对）
EXEMPT = {
    "agent_runtime/egress.py": "守卫自身的实现，必须挂钩标准库才能拦截",
    "agent_runtime/llm/gateway.py": "私有网关适配器，仅 AGENT_LLM_MODE=gateway 时构造",
    "scripts/selftest.py": "自检故意发起一次外发，用来证明守卫会拦下并记账",
    "scripts/egress_optional_probe.py": "可选钩子探针，专门验证 requests/httpx 挂载与还原",
    "scripts/evidence.py": "本地跑 pytest/矩阵并把原始输出写进 docs/checks",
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


def scan_source(rel_path: str, text: str) -> list[tuple[int, str]]:
    """返回 [(行号, 符号)]；空列表表示该文件没有网络/子进程符号。"""
    tree = ast.parse(text, filename=rel_path)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _module_root(alias.name) in BLOCKED_MODULES:
                    hits.append((node.lineno, "import " + alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and _module_root(node.module) in BLOCKED_MODULES:
                hits.append((node.lineno, "from " + str(node.module) + " import ..."))
        elif isinstance(node, ast.Call):
            name = _call_name(node)
            if len(name) >= 2 and name[:2] in BLOCKED_CALLS:
                hits.append((node.lineno, ".".join(name)))
    return hits


def _iter_files() -> list[Path]:
    files: list[Path] = []
    for folder in SCAN_DIRS:
        for path in sorted((ROOT / folder).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            files.append(path)
    return files


def audit() -> tuple[int, list[str], int]:
    """返回 (违规数, 违规明细行, 扫描模块数)。"""
    violations: list[list[str]] = []
    files = _iter_files()
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        hits = scan_source(rel, text)
        if not hits:
            continue
        is_core = any(rel == p or rel.startswith(p) for p in CORE_PREFIXES)
        if rel in EXEMPT and not is_core:
            continue
        for lineno, symbol in hits:
            violations.append(["%s:%d  %s" % (rel, lineno, symbol)])
    return len(violations), [v[0] for v in violations], len(files)


def main() -> int:
    count, details, scanned = audit()
    for line in details:
        print("VIOLATION " + line)
    if count:
        print("NO-EGRESS AUDIT FAILED (%d violations in %d modules)" % (count, scanned))
        return 1
    for rel, reason in sorted(EXEMPT.items()):
        print("EXEMPT %s  %s" % (rel, reason))
    print("NO-EGRESS AUDIT OK (scanned %d modules, 0 violations)" % scanned)
    return 0


if __name__ == "__main__":
    sys.exit(main())
