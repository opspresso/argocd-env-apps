"""Render the router's public, database and service-to-service deployment boundaries."""
import pytest
import yaml

from test_agent_platform import ROOT, manifests, resource
from test_agent_memory_maintenance import render


@pytest.mark.parametrize("platform", ["eks"])
def test_models_readiness_native_identity_and_consumer_network(platform):
    config = resource("agent-models", platform, "ConfigMap", "agent-models")["data"]
    assert config["AUTH_BASE_URL"] == "https://models.agrt.dev"
    assert config["IDENTITY_ISSUER"] == "https://agentops.agrt.dev/identity"
    assert config["IDENTITY_URL"] == "http://agentops-identity.agentops.svc.cluster.local:3000/identity"
    assert not any(name.startswith("OIDC_") for name in config)
    deployment = resource("agent-models", platform, "Deployment", "agent-models")["spec"]
    pod = deployment["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    container = pod["containers"][0]
    assert container["readinessProbe"]["httpGet"] == {"path": "/api/ready", "port": 3000}
    assert container["livenessProbe"]["httpGet"] == {"path": "/api/health", "port": 3000}
    assert container["startupProbe"]["httpGet"] == container["livenessProbe"]["httpGet"]
    # SIGTERM -> preStop sleep -> drain admitted requests -> settle (~30s) -> close responses (10s).
    pre_stop = int(container["lifecycle"]["preStop"]["exec"]["command"][-1].split()[-1])
    drain = int(config["MODELS_SHUTDOWN_GRACE_MS"]) // 1000
    assert drain >= int(config["MODELS_REQUEST_TIMEOUT_MS"]) // 1000
    assert pod["terminationGracePeriodSeconds"] >= pre_stop + drain + 30 + 10 + 30
    refs = resource("agent-models", platform, "ExternalSecret", "agent-models-external")["spec"]["data"]
    refs = {entry["secretKey"]: entry["remoteRef"]["key"] for entry in refs}
    assert refs == {
        "DATABASE_URL": f"/k8s/{platform}-demo/agent-platform/database-url",
        "METRICS_BEARER_TOKEN": f"/k8s/{platform}-demo/agent-models/metrics-bearer-token",
        "AUTH_SECRET": f"/k8s/{platform}-demo/agent-models/auth-secret",
        "AES_ENCRYPTION_KEY": f"/k8s/{platform}-demo/agent-models/aes-encryption-key",
    }
    ingress = resource("agent-models", platform, "NetworkPolicy", "agent-models")["spec"]["ingress"][0]
    assert ingress["ports"] == [{"protocol": "TCP", "port": 3000}]
    peers = {peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] for peer in ingress["from"] if "namespaceSelector" in peer}
    assert peers == {"agent-studio", "agent-memory", "agent-knowledge", "agent-forge", "istio-system", "addon-prometheus"}
    assert not any(doc["kind"] == "PersistentVolumeClaim" for doc in manifests("agent-models", platform))
    assert resource("agent-models", platform, "HTTPRoute", "agent-models")["spec"]["hostnames"] == ["models.agrt.dev"]


@pytest.mark.parametrize("platform", ["eks"])
def test_models_maintenance_stops_dispatch_without_removing_configuration(platform, tmp_path):
    env = yaml.safe_load((ROOT / "env" / f"{platform}-demo.yaml").read_text())
    env["agent_models_maintenance"] = True
    docs = render("agent-models", env, tmp_path)
    assert next(doc for doc in docs if doc["kind"] == "Deployment")["spec"]["replicas"] == 0
    assert not any(doc["kind"] == "HorizontalPodAutoscaler" for doc in docs)
    assert any(doc["kind"] == "ExternalSecret" and doc["metadata"]["name"] == "agent-models-external" for doc in docs)
