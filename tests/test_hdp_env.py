"""SEC-1: secrets are read from the environment first, then from a Docker secret file, then
from .env; endpoints default to the local stack and follow the environment."""

import os
from pathlib import Path

import pytest

from hdp_env import application_name, fhir_url, landing_endpoint, secret, warehouse_dsn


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


def test_docker_secret_file_is_read_before_env_file(
    env_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "postgres_password").write_text("from-docker-secret\n")
    assert secret("POSTGRES_PASSWORD", env_file, secrets_dir) == "from-docker-secret"


def test_secrets_dir_comes_from_the_environment(
    env_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    (tmp_path / "postgres_password").write_text("from-hdp-secrets-dir")
    monkeypatch.setenv("HDP_SECRETS_DIR", str(tmp_path))
    assert secret("POSTGRES_PASSWORD", env_file) == "from-hdp-secrets-dir"


def test_an_empty_docker_secret_falls_back_to_the_env_file(
    env_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    (tmp_path / "postgres_password").write_text("\n")
    assert secret("POSTGRES_PASSWORD", env_file, tmp_path) == "from-file"


def test_environment_wins_over_docker_secret(
    env_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "from-environment")
    (tmp_path / "postgres_password").write_text("from-docker-secret")
    assert secret("POSTGRES_PASSWORD", env_file, tmp_path) == "from-environment"


def test_warehouse_dsn_uses_the_configured_host(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HDP_DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.setenv("HDP_SECRETS_DIR", "/nonexistent")
    monkeypatch.setenv("HDP_PG_HOST", "postgres")
    monkeypatch.setenv("HDP_PG_PORT", "5432")
    assert warehouse_dsn(env_file) == "postgresql://hdp_admin:from-file@postgres:5432/healthcare"


def test_warehouse_dsn_defaults_to_the_local_port(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("HDP_DATABASE_URL", "POSTGRES_PASSWORD", "HDP_PG_HOST", "HDP_PG_PORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HDP_SECRETS_DIR", "/nonexistent")
    assert warehouse_dsn(env_file).endswith("@127.0.0.1:45432/healthcare")


def test_endpoints_default_to_local_ports_and_follow_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HDP_S3_ENDPOINT", raising=False)
    monkeypatch.delenv("HDP_FHIR_URL", raising=False)
    assert landing_endpoint() == "http://127.0.0.1:48333"
    assert fhir_url() == "http://127.0.0.1:48090/fhir"
    monkeypatch.setenv("HDP_S3_ENDPOINT", "http://seaweedfs:8333")
    monkeypatch.setenv("HDP_FHIR_URL", "http://hapi:8080/fhir")
    assert landing_endpoint() == "http://seaweedfs:8333"
    assert fhir_url() == "http://hapi:8080/fhir"


def test_an_airflow_task_names_its_dag_and_task(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIRFLOW_CTX_DAG_ID", "mpi_deid_omop")
    monkeypatch.setenv("AIRFLOW_CTX_TASK_ID", "deid_build")
    assert application_name() == "airflow/mpi_deid_omop/deid_build"


def test_a_platform_tool_names_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AIRFLOW_CTX_DAG_ID", raising=False)
    assert application_name().startswith("hdp/")
    assert len(application_name()) <= 63


def test_connections_carry_the_application_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PGAPPNAME", "")
    monkeypatch.delenv("PGAPPNAME")
    monkeypatch.setenv("HDP_DATABASE_URL", "postgresql://u:p@db:5432/x")
    monkeypatch.setenv("AIRFLOW_CTX_DAG_ID", "audit_load")
    monkeypatch.setenv("AIRFLOW_CTX_TASK_ID", "load")
    warehouse_dsn()
    assert os.environ["PGAPPNAME"] == "airflow/audit_load/load"
