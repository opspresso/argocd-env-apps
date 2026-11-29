"""Model roles name Agent Models selections declared per cluster, never provider settings."""
import json

from jinja2 import Environment, FileSystemLoader, StrictUndefined, UndefinedError
import pytest
import yaml

from test_agent_platform import ROOT, resource

ROLE_ENV = {
    "agent-memory": {"embedding": "EMBEDDING_MODEL", "reranker": "RERANKER_MODEL",
                     "decision": "DECISION_MODEL", "dream": "DREAM_MODEL"},
    "agent-knowledge": {"embedding": "EMBEDDING_MODEL", "reranker": "RERANKER_MODEL",
                     "extraction": "EXTRACTION_MODEL", "verification": "VERIFICATION_MODEL"},
}


@pytest.mark.parametrize("platform", ["eks"])
@pytest.mark.parametrize("chart", sorted(ROLE_ENV))
def test_declared_roles_reach_the_service_and_undeclared_roles_stay_unset(chart, platform):
    env = yaml.safe_load((ROOT / "env" / f"{platform}-demo.yaml").read_text())
    models = env[chart.replace("-", "_")].get("models", {})
    config = resource(chart, platform, "ConfigMap", chart)["data"]
    for key, name in ROLE_ENV[chart].items():
        assert config.get(name) == models.get(key)


@pytest.mark.parametrize("platform", ["eks"])
def test_knowledge_audio_options_match_its_strict_schema(platform):
    env = yaml.safe_load((ROOT / "env" / f"{platform}-demo.yaml").read_text())
    models = env["agent_knowledge"].get("models", {})
    config = resource("agent-knowledge", platform, "ConfigMap", "agent-knowledge")["data"]
    expected = [{"id": models[kind], "kind": kind} for kind in ("transcription", "summary") if kind in models]
    if not expected:
        assert "AUDIO_PROCESSING_OPTIONS" not in config
        return
    options = json.loads(config["AUDIO_PROCESSING_OPTIONS"])
    assert options == expected
    assert len({option["id"] for option in options}) == len(options)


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
