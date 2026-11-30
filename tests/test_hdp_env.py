"""SEC-1: secrets are read from the environment first, then from .env."""

from pathlib import Path

import pytest

from hdp_env import secret, warehouse_dsn


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    path = tmp_path / ".env"
    path.write_text("# local secrets\n\nPOSTGRES_PASSWORD=from-file\nFERNET=abc=\nEMPTY=\n")
    return path


def test_reads_value_from_env_file(env_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    assert secret("POSTGRES_PASSWORD", env_file) == "from-file"


def test_keeps_equals_signs_in_values(env_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FERNET", raising=False)
    assert secret("FERNET", env_file) == "abc="


def test_environment_wins_over_env_file(env_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "from-environment")
    assert secret("POSTGRES_PASSWORD", env_file) == "from-environment"


@pytest.mark.parametrize("name", ["MISSING", "EMPTY"])
def test_missing_or_empty_secret_raises(
    env_file: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.delenv(name, raising=False)
    with pytest.raises(KeyError, match="make secrets"):
        secret(name, env_file)


def test_missing_env_file_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    with pytest.raises(KeyError, match="make secrets"):
        secret("POSTGRES_PASSWORD", tmp_path / ".env")


def test_warehouse_dsn_prefers_the_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HDP_DATABASE_URL", "postgresql://u:p@db:5432/x")
    assert warehouse_dsn() == "postgresql://u:p@db:5432/x"


def test_warehouse_dsn_uses_the_admin_password(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HDP_DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    assert warehouse_dsn(env_file) == "postgresql://hdp_admin:from-file@127.0.0.1:45432/healthcare"
