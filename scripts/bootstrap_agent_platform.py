#!/usr/bin/env python3
"""Create missing platform secrets without rotating credentials or changing databases."""

import argparse
import base64
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
from urllib.parse import quote
import uuid

import yaml


def aws(region, *arguments, payload=None):
    command = ["aws", "--region", region, "--output", "json", *arguments]
    if payload is None:
        result = subprocess.run(command, capture_output=True, text=True)
    else:
        # Private request files keep credentials out of argv and error output.
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json") as request:
            json.dump(payload, request)
            request.flush()
            result = subprocess.run(command + ["--cli-input-json", f"file://{request.name}"],
                                    capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"AWS {' '.join(arguments[:2])} failed (exit {result.returncode})")
    return json.loads(result.stdout)


# AgentOps Identity clients (agentops charts/agentops): Identity and each client read the same generated secret.
# Models holds no client secret.
IDENTITY_CLIENTS = ("console", "studio", "memory", "knowledge", "forge", "runway", "models")

# Values that existing data depends on. A migrated database stays readable only when the new cluster uses the same
# keys and the same Identity organization, which Forge rows and checkpoint AAD carry.
CONTINUITY = (
    "agent-studio/aes-encryption-key", "agent-memory/auth-secret",
    "agent-forge/checkpoint-secret", "agent-forge/model-secret", "agent-forge/git-delegation-secret",
    "agent-models/auth-secret", "agent-models/aes-encryption-key", "agent-knowledge/auth-secret",
    "agentops-identity/auth-secret", "agentops-identity/encryption-key", "agentops-identity/organization-id",
    *(f"agentops-identity/client-secret-{client}" for client in IDENTITY_CLIENTS),
)
# rovr's database (on the same PostgreSQL) holds subscription tokens, GitHub user tokens and sign-in state sealed with
# this key. Copied only when the target cluster declares rovr; the source must then have it.
ROVR_CONTINUITY = ("rovr/secret-key",)

# Identity parameters that people decide. argocd-env-addons install/eks/secrets.sh creates the Dex client
# (agentops-identity/oidc-client-id and oidc-client-secret). Git hosts and their client secrets are installation
# settings that administrators add in AgentOps Settings.
IDENTITY_PROVIDED = ("admin-emails",)


# rovr parameters that come from the GitHub App, never generated. Accounts connect their own model subscriptions in
# rovr; the platform holds no provider key.
ROVR_PROVIDED = ("github-app-id", "github-app-private-key", "github-client-id", "github-client-secret",
                 "github-webhook-secret")


def parameter_values(prefix, existing, delivery=False, rovr=False, documents=False):
    values = {}

    def secret(path, generate=lambda: secrets.token_hex(32)):
        key = f"{prefix}/{path}"
        values[key] = existing.get(key) or generate()
        return values[key]

    postgres = secret("agent-studio/postgres-password")
    values[f"{prefix}/agent-platform/database-url"] = (
        f"postgresql://agent_studio:{quote(postgres, safe='')}"
        "@postgres.agent-studio.svc.cluster.local:5432/agent_platform")
    for service in ("agent-studio", "agent-memory", "agent-knowledge", "agent-forge", "agentops", "agentops-identity", "agent-models"):
        secret(f"{service}/metrics-bearer-token")
    for path in ("agent-studio/schedule-scan-token", "agent-memory/auth-secret",
                 "agent-knowledge/auth-secret", "agent-forge/checkpoint-secret",
                 "agent-forge/model-secret", "agent-forge/git-delegation-secret", "agent-models/auth-secret",
                 "agentops-identity/auth-secret",
                 *(f"agentops-identity/client-secret-{client}" for client in IDENTITY_CLIENTS)):
        secret(path)
    # Studio, Models and Identity require canonical base64 of exactly 32 bytes.
    for path in ("agent-studio/aes-encryption-key", "agent-models/aes-encryption-key", "agentops-identity/encryption-key"):
        secret(path, lambda: base64.b64encode(secrets.token_bytes(32)).decode("ascii"))
    # The organization every Identity token names; Forge finds its rows by it. Identity requires a UUID that never
    # changes after the first sign-in.
    secret("agentops-identity/organization-id", lambda: str(uuid.uuid4()))
    if documents:
        secret("agent-documents/metrics-bearer-token")
        password = secret("agent-documents/postgres-password")
        values[f"{prefix}/agent-documents/database-url"] = (
            f"postgresql://agent_documents:{quote(password, safe='')}"
            "@postgres.agent-studio.svc.cluster.local:5432/agent_platform")
    if delivery:
        secret("agent-runway/metrics-bearer-token")
        secret("delivery-pool/postgres-password")
        # Delivery administers the pool as a non-superuser; the pool bootstrap sets this password.
        admin = secret("agent-runway/pool-admin-password")
        values[f"{prefix}/agent-runway/pool-database-url"] = (
            f"postgresql://delivery_admin:{quote(admin, safe='')}"
            "@postgres.delivery-pool.svc.cluster.local:5432/postgres")
    if rovr:
        # rovr owns a database and role on the shared PostgreSQL; its chart's bootstrap Job sets this password.
        password = secret("rovr/postgres-password")
        values[f"{prefix}/rovr/database-url"] = (
            f"postgresql://rovr:{quote(password, safe='')}"
            "@postgres.agent-studio.svc.cluster.local:5432/rovr?sslmode=disable")
        # secret-key seals the subscription tokens, GitHub user tokens and sign-in state that rovr stores; replacing
        # it makes them unreadable (ROVR_CONTINUITY).
        for path in ("rovr/session-secret", "rovr/run-token-secret", "rovr/metrics-bearer-token", "rovr/secret-key"):
            secret(path)
    return values


def read_parameters(region, names):
    """Current Secrets Manager values by name; a name without a secret is absent from the result."""
    values = {}
    # BatchGetSecretValue accepts at most twenty secret IDs per request.
    for offset in range(0, len(names), 20):
        response = aws(region, "secretsmanager", "batch-get-secret-value", "--secret-id-list", *names[offset:offset + 20])
        failures = [error for error in response.get("Errors", []) if error.get("ErrorCode") != "ResourceNotFoundException"]
        if failures:
            # Names only: an error entry never carries a value.
            raise RuntimeError("Secrets Manager read failed: " + ", ".join(
                f"{error.get('SecretId')} ({error.get('ErrorCode')})" for error in failures))
        values.update({entry["Name"]: entry["SecretString"] for entry in response["SecretValues"]})
    return values


def continuity_values(region, source, prefix, rovr=False):
    """Source values for CONTINUITY (and ROVR_CONTINUITY with rovr), keyed by target path; every source value must exist."""
    paths = (*CONTINUITY, *(ROVR_CONTINUITY if rovr else ()))
    names = [f"/k8s/{source}/{path}" for path in paths]
    values = read_parameters(region, names)
    missing = [name for name in names if name not in values]
    if missing:
        raise RuntimeError("Source cluster lacks continuity parameters: " + ", ".join(missing))
    return {f"{prefix}/{path}": values[f"/k8s/{source}/{path}"] for path in paths}


def bootstrap(cluster, region, apply=False, copy_from=None, delivery=False, rovr=False, documents=False):
    prefix = f"/k8s/{cluster}"
    copied = continuity_values(region, copy_from, prefix, rovr) if copy_from else {}
    names = list(dict.fromkeys([*parameter_values(prefix, {}, delivery, rovr, documents), *copied]))
    existing = read_parameters(region, names)
    desired = {**parameter_values(prefix, {**copied, **existing}, delivery, rovr, documents), **copied}
    mismatches = [name for name, value in existing.items() if value != desired[name]]
    if mismatches:
        raise RuntimeError("Inconsistent connection parameters; review without rotating: " + ", ".join(mismatches))
    missing = [name for name in names if name not in existing]
    for name in missing:
        if apply:
            # CreateSecret never replaces an existing secret.
            aws(region, "secretsmanager", "create-secret", payload={"Name": name, "SecretString": desired[name]})
        source = f" (from {copy_from})" if name in copied else ""
        print(f"{'Created' if apply else 'Missing'}: {name}{source}")
    print(f"{len(existing)} existing, {len(missing)} {'created' if apply else 'missing'} parameters")
    print("Prepare the Identity bootstrap administrators: "
          + ", ".join(f"{prefix}/agentops-identity/{name}" for name in IDENTITY_PROVIDED))
    if rovr:
        print("Prepare from the rovr GitHub App: "
              + ", ".join(f"{prefix}/rovr/{name}" for name in ROVR_PROVIDED))
    return 0 if apply or not missing else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cluster", required=True)
    parser.add_argument("--apply", action="store_true", help="Create missing secrets; never overwrite")
    parser.add_argument("--copy-from", metavar="CLUSTER",
                        help="Copy data-continuity values (keys, Identity organization and clients, and rovr's sealing key "
                             "when rovr is declared) from this cluster")
    args = parser.parse_args()
    if args.copy_from == args.cluster:
        parser.error("--copy-from must name a different cluster")
    env_path = Path(__file__).resolve().parents[1] / "env" / f"{args.cluster}.yaml"
    env = yaml.safe_load(env_path.read_text())
    if env.get("env") != "eks" or env.get("cluster") != args.cluster:
        parser.error("Select a cluster declared in env/<cluster>.yaml")
    account = aws(env["aws_region"], "sts", "get-caller-identity")["Account"]
    if account != str(env["aws_account_id"]):
        parser.error("AWS account does not match the selected cluster")
    return bootstrap(args.cluster, env["aws_region"], args.apply, args.copy_from, "agent_runway" in env, "rovr" in env, "agent_documents" in env)


if __name__ == "__main__":
    raise SystemExit(main())
