"""Model roles name Agent Models selections declared per cluster, never provider settings."""
import json

from jinja2 import Environment, FileSystemLoader, StrictUndefined, UndefinedError
import pytest
import yaml

from test_agent_platform import ROOT, resource

# Service settings administrators change in the AgentOps console. Each service keeps them in its own settings row and
# adopts a set variable once at boot, so GitOps no longer renders them.
MANAGED = {
    "agent-memory": ("EMBEDDING_MODEL", "EMBEDDING_MIN_SCORE", "RERANKER_MODEL", "RERANKER_TIMEOUT_MS", "RERANKER_MIN_SCORE",
                     "DECISION_MODEL", "DECISION_TIMEOUT_MS", "MEMORY_LANGUAGE", "DREAM_MODEL", "DREAM_TIMEOUT_MS",
                     "DREAM_SCHEDULE", "DREAM_TIME_ZONE", "DREAM_CONTINUOUS", "AI_PROVIDER_MAX_CONCURRENCY",
                     "AI_PROVIDER_REQUESTS_PER_MINUTE", "AI_ORGANIZATION_REQUESTS_PER_MINUTE", "AI_USER_REQUESTS_PER_MINUTE"),
    "agent-knowledge": ("EMBEDDING_MODEL", "EMBEDDING_MIN_SCORE", "RERANKER_MODEL", "RERANKER_TIMEOUT_MS", "RERANKER_MIN_SCORE",
                        "EXTRACTION_MODEL", "VERIFICATION_MODEL", "KNOWLEDGE_EXTRACTION_LANGUAGE",
                        "KNOWLEDGE_ENRICHMENT_CONCURRENCY", "AUDIO_PROCESSING_OPTIONS", "AI_PROVIDER_MAX_CONCURRENCY",
                        "AI_PROVIDER_REQUESTS_PER_MINUTE", "AI_ORGANIZATION_REQUESTS_PER_MINUTE", "AI_USER_REQUESTS_PER_MINUTE",
                        "AI_BATCH_MAX_CONCURRENCY", "AI_BATCH_REQUESTS_PER_MINUTE", "AI_BATCH_ORGANIZATION_REQUESTS_PER_MINUTE",
                        "AI_BATCH_USER_REQUESTS_PER_MINUTE", "DOCUMENT_STORAGE_QUOTA_BYTES", "DOCUMENT_PENDING_QUOTA",
                        "DOCUMENT_UPLOADS_PER_USER_PER_HOUR"),
    "agent-forge": ("FORGE_SUSPENDED_WORKSPACE_RETENTION_DAYS", "FORGE_CLOSED_CHECKPOINT_RETENTION_DAYS",
                    "FORGE_CLOSED_WORKSPACE_RETENTION_DAYS"),
}


@pytest.mark.parametrize("platform", ["eks"])
@pytest.mark.parametrize("chart", sorted(MANAGED))
def test_service_settings_are_not_deployment_values(chart, platform):
    config = resource(chart, platform, "ConfigMap", chart)["data"]
    assert not set(MANAGED[chart]) & set(config)
    assert config["MODELS_URL"] == "http://agent-models.agent-models.svc.cluster.local:3000"


# Studio settings an administrator changes in the AgentOps console. Studio keeps them in its settings row; a set
# variable only seeds an empty field once at boot, so GitOps no longer renders them.
STUDIO_MANAGED = ("SERVICE_NAME", "CATALOG_MIN_SCORE", "MAX_CONCURRENT_RUNS_PER_ACTOR", "RERANKER_MIN_SCORE",
                  "SLACK_LOADING_INDICATOR", "PLUGINS_REPO", "PLUGINS_REPO_BRANCH", "PLUGINS_REPO_TOKEN",
                  "ARTIFACT_ACCESS_MODE", "UNKNOWN_MODEL_POLICY", "MODEL_USAGE_DEFAULTS", "MEMBER_TIER_DEFAULTS",
                  "CAPABILITY_VISIBILITY_DEFAULTS")


@pytest.mark.parametrize("platform", ["eks"])
def test_studio_settings_are_not_deployment_values(platform):
    config = resource("agent-studio", platform, "ConfigMap", "agent-studio")["data"]
    secret = resource("agent-studio", platform, "ExternalSecret", "agent-studio-external")
    secret_names = {item["secretKey"] for item in secret["spec"]["data"]}
    assert not set(STUDIO_MANAGED) & (set(config) | secret_names)
    assert config["MODELS_URL"] == "http://agent-models.agent-models.svc.cluster.local:3000"


@pytest.mark.parametrize("platform", ["eks"])
def test_forge_model_roles_have_one_config_source(platform):
    env = yaml.safe_load((ROOT / "env" / f"{platform}-demo.yaml").read_text())
    expected = env["agent_forge"]["model_roles"]
    config = resource("agent-forge", platform, "ConfigMap", "agent-forge")["data"]
    secret = resource("agent-forge", platform, "ExternalSecret", "agent-forge-external")
    secret_names = {item["secretKey"] for item in secret["spec"]["data"]}
    assert json.loads(config["FORGE_MODEL_CHANNELS"]) == expected
    assert "FORGE_MODEL_CHANNELS" not in secret_names
    assert len({role["id"] for role in expected}) == len(expected)
    assert all(set(role) == {"id", "runtime", "model", "protocol", "maxOutputTokens", "maxRequestsPerRun"} for role in expected)


def test_forge_requires_declared_model_roles():
    env = yaml.safe_load((ROOT / "env" / "eks-demo.yaml").read_text())
    del env["agent_forge"]["model_roles"]
    template = Environment(loader=FileSystemLoader(ROOT / "charts" / "agent-forge"),
                           undefined=StrictUndefined).get_template("values-template.yaml.j2")
    with pytest.raises(UndefinedError, match="model_roles"):
        template.render(env)
