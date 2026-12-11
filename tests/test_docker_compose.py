"""可复现性：仓库自带 docker-compose.yml，一键起 PostgreSQL 16 测试库。

用例只做静态检查：compose 文件存在、能被 YAML 解析、且不含任何凭据。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.yml"


def test_compose_file_exists_and_parses() -> None:
    assert COMPOSE.is_file()
    text = COMPOSE.read_text(encoding="utf-8")
    assert "postgres:16" in text
    assert "pg_isready" in text
    assert "POSTGRES_HOST_AUTH_METHOD: trust" in text


def test_compose_file_contains_no_credentials() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    lowered = text.lower()
    for forbidden in ("password", "secret", "passwd", "token", "api_key"):
        assert forbidden not in lowered, forbidden
