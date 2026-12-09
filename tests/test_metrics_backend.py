import pytest
import yaml

from test_platform_resources import render


@pytest.mark.parametrize("chart", ["agent-studio", "agent-memory", "agent-knowledge", "agent-forge", "agentops", "agent-models", "agent-documents"])
def test_prometheus_backend_renders_a_service_monitor(chart):
    result = render(f"charts/{chart}", ["values.yaml", "eks/values-eks-demo.yaml"],
                    ["--api-versions", "monitoring.coreos.com/v1"])
    assert result.returncode == 0, result.stderr
    manifests = [item for item in yaml.safe_load_all(result.stdout) if item]
    monitors = [item for item in manifests if item["kind"] == "ServiceMonitor"]
    assert monitors
    assert all(item["metadata"]["labels"]["release"] == "prometheus-eks-demo" for item in monitors)
    assert any(item["kind"] == "Service" for item in manifests)


@pytest.mark.parametrize("service", ["agentops", "agentops-identity", "agent-models", "agent-documents"])
def test_process_scraper_and_app_use_the_same_dedicated_bearer(service):
    from test_agent_platform import resource

    chart = "agentops" if service == "agentops-identity" else service
    monitor = resource(chart, "eks", "ServiceMonitor", service)["spec"]
    endpoint, = monitor["endpoints"]
    assert endpoint["path"] == "/api/metrics"
    assert endpoint["authorization"] == {"type": "Bearer", "credentials": {"name": f"{service}-metrics", "key": "token"}}
    scraper = resource(chart, "eks", "ExternalSecret", f"{service}-metrics")["spec"]["data"]
    bearer, = scraper
    assert bearer == {"secretKey": "token", "remoteRef": {"key": f"/k8s/eks-demo/{service}/metrics-bearer-token"}}
    entries = resource(chart, "eks", "ExternalSecret", f"{service}-external")["spec"]["data"]
    assert {"secretKey": "METRICS_BEARER_TOKEN", "remoteRef": bearer["remoteRef"]} in entries
