"""Offline static/YAML checks for Docker, Compose, Prometheus and GitHub Actions workflows.

Note: Docker image build & container smoke are executed on GitHub Actions ubuntu-latest
runners (this dev machine intentionally has no Docker Desktop installed).
"""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SHA_PIN_RE = re.compile(r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")


def _yaml_doc(rel: str):
    return yaml.safe_load((ROOT / rel).read_text(encoding="utf-8"))


def _workflow_triggers(doc: dict):
    # PyYAML (YAML 1.1) parses unquoted `on:` key as boolean True.
    return doc.get("on", doc.get(True))


def test_dockerfile_non_root_healthcheck_and_safe_copies():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "uv sync --frozen --no-dev --no-editable" in text
    assert "USER appuser" in text and "\nUSER root" not in text
    assert "HEALTHCHECK" in text and "/healthz" in text
    assert "EXPOSE 8000" in text
    assert "PAPER_AGENT_TASK_DB=/app/.cache/tasks.sqlite" in text
    # Never COPY repo root wholesale (prevents accidental .env inclusion).
    assert "COPY . ." not in text and "COPY . ./" not in text


def test_dockerignore_excludes_env_and_secrets():
    lines = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    stripped = {l.strip() for l in lines if l.strip() and not l.strip().startswith("#")}
    assert ".env" in stripped and ".env.*" in stripped
    assert ".venv" in stripped and ".git" in stripped and ".cache" in stripped
    assert "!.env.example" in stripped


def test_compose_yaml_no_redis_and_prometheus_profile():
    doc = _yaml_doc("docker-compose.yml")
    services = doc["services"]
    assert "api" in services and "prometheus" in services
    assert all("redis" not in k.lower() for k in services)
    assert all("redis" not in str(v).lower() for v in services.values())
    prom = services["prometheus"]
    assert prom["profiles"] == ["monitoring"]
    assert prom["image"].startswith("prom/prometheus:") and not prom["image"].endswith(":latest")
    assert "api" in prom["depends_on"]
    for svc in services.values():
        assert "env_file" not in svc  # never fail fresh-clone compose config on missing .env


def test_prometheus_scrape_config():
    doc = _yaml_doc("deploy/prometheus.yml")
    jobs = {j["job_name"]: j for j in doc["scrape_configs"]}
    assert "paper-agent" in jobs
    ja = jobs["paper-agent"]
    assert ja["metrics_path"] == "/metrics"
    targets = [t for sc in ja["static_configs"] for t in sc["targets"]]
    assert "api:8000" in targets


@pytest.mark.parametrize("wf", [".github/workflows/eval.yml", ".github/workflows/docker.yml"])
def test_github_actions_pin_shas_and_permissions(wf):
    doc = _yaml_doc(wf)
    assert _workflow_triggers(doc) is not None
    assert doc.get("permissions", {}).get("contents") == "read"
    for job in doc["jobs"].values():
        assert job["runs-on"] == "ubuntu-latest"
        for step in job["steps"]:
            if "uses" in step:
                assert SHA_PIN_RE.match(step["uses"]), f"unpinned action: {step['uses']}"
            if "setup-uv" in step.get("uses", ""):
                assert str(step["with"]["version"]) == "0.8.19"


def test_eval_workflow_separates_offline_gate_from_semantic():
    jobs = _yaml_doc(".github/workflows/eval.yml")["jobs"]
    assert "eval" in jobs and "semantic" in jobs
    # Offline PR/push gate never references secrets and runs explicit --no-llm.
    assert "secrets." not in yaml.safe_dump(jobs["eval"])
    assert "--no-llm" in yaml.safe_dump(jobs["eval"])
    # Semantic job only on manual dispatch / schedule, guarded by precheck output.
    assert "pull_request" not in jobs["semantic"]["if"]
    sem_text = yaml.safe_dump(jobs["semantic"])
    assert "configured=false" in sem_text and "steps.precheck.outputs.configured" in sem_text


def test_docker_workflow_has_real_container_smoke():
    doc = _yaml_doc(".github/workflows/docker.yml")
    assert _workflow_triggers(doc).get("pull_request") is not None
    steps_text = yaml.safe_dump(doc["jobs"]["docker"])
    for needle in ("docker build", "docker run", "/healthz", "/metrics", "no_llm", "artifacts/"):
        assert needle in steps_text
