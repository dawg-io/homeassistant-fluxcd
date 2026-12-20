"""Tests for FluxCD integration data models and parsing helpers."""

from __future__ import annotations

# Import from fluxcd_k8s.models using the package structure set up
# in conftest.py, which bypasses __init__.py (requires homeassistant).
from fluxcd_k8s.models import (
    FluxCondition,
    determine_ready_status,
    get_ready_condition,
    parse_conditions,
    parse_controller_deployment,
    parse_flux_resource,
)


# --- Fixtures ---

def _make_condition(
    cond_type: str = "Ready",
    status: str = "True",
    reason: str = "Succeeded",
    message: str = "All good",
    last_transition_time: str = "2024-01-01T00:00:00Z",
) -> dict:
    return {
        "type": cond_type,
        "status": status,
        "reason": reason,
        "message": message,
        "lastTransitionTime": last_transition_time,
    }


def _make_raw_resource(
    kind: str = "GitRepository",
    name: str = "test-repo",
    namespace: str = "flux-system",
    conditions: list[dict] | None = None,
    spec: dict | None = None,
    status_extra: dict | None = None,
) -> dict:
    status = {}
    if conditions is not None:
        status["conditions"] = conditions
    if status_extra:
        status.update(status_extra)
    return {
        "metadata": {"name": name, "namespace": namespace},
        "spec": spec or {},
        "status": status,
    }


# --- parse_conditions ---

class TestParseConditions:
    def test_empty_status(self):
        assert parse_conditions({}) == []

    def test_empty_conditions_list(self):
        assert parse_conditions({"conditions": []}) == []

    def test_single_condition(self):
        conds = parse_conditions({"conditions": [_make_condition()]})
        assert len(conds) == 1
        assert conds[0].type == "Ready"
        assert conds[0].status == "True"
        assert conds[0].reason == "Succeeded"
        assert conds[0].message == "All good"
        assert conds[0].last_transition_time == "2024-01-01T00:00:00Z"

    def test_multiple_conditions(self):
        conds = parse_conditions(
            {
                "conditions": [
                    _make_condition(cond_type="Ready", status="True"),
                    _make_condition(cond_type="Reconciling", status="False"),
                ]
            }
        )
        assert len(conds) == 2

    def test_missing_fields(self):
        """Conditions with missing fields should default to empty strings."""
        conds = parse_conditions({"conditions": [{"type": "Ready"}]})
        assert len(conds) == 1
        assert conds[0].status == ""
        assert conds[0].reason == ""
        assert conds[0].message == ""
        assert conds[0].last_transition_time == ""


# --- get_ready_condition ---

class TestGetReadyCondition:
    def test_found(self):
        conds = [
            FluxCondition("Reconciling", "False", "", "", ""),
            FluxCondition("Ready", "True", "OK", "msg", "ts"),
        ]
        ready = get_ready_condition(conds)
        assert ready is not None
        assert ready.status == "True"
        assert ready.reason == "OK"

    def test_not_found(self):
        conds = [FluxCondition("Reconciling", "False", "", "", "")]
        assert get_ready_condition(conds) is None

    def test_empty_list(self):
        assert get_ready_condition([]) is None


# --- determine_ready_status ---

class TestDetermineReadyStatus:
    def test_ready(self):
        conds = [FluxCondition("Ready", "True", "", "", "")]
        assert determine_ready_status(conds) == "ready"

    def test_not_ready(self):
        conds = [FluxCondition("Ready", "False", "", "", "")]
        assert determine_ready_status(conds) == "not_ready"

    def test_unknown_status_value(self):
        conds = [FluxCondition("Ready", "Unknown", "", "", "")]
        assert determine_ready_status(conds) == "unknown"

    def test_no_ready_condition_with_reconciling(self):
        """No Ready condition but Reconciling=True should return progressing."""
        conds = [FluxCondition("Reconciling", "True", "", "", "")]
        assert determine_ready_status(conds) == "progressing"

    def test_not_ready_with_reconciling(self):
        """Ready=False wins over Reconciling=True: a failure is not progress."""
        conds = [
            FluxCondition("Ready", "False", "", "", ""),
            FluxCondition("Reconciling", "True", "", "", ""),
        ]
        assert determine_ready_status(conds) == "not_ready"

    def test_failing_kustomization_that_flux_keeps_retrying(self):
        """kustomize-controller: Ready=False + Reconciling=ProgressingWithRetry."""
        conds = [
            FluxCondition("Reconciling", "True", "ProgressingWithRetry", "", ""),
            FluxCondition("Ready", "False", "BuildFailed", "kustomize build failed", ""),
        ]
        assert determine_ready_status(conds) == "not_ready"

    def test_failing_source_during_a_retry_attempt(self):
        """source-controller: the failure stays while a new attempt is running."""
        conds = [
            FluxCondition("Reconciling", "True", "Progressing", "", ""),
            FluxCondition("Ready", "False", "GitOperationFailed", "", ""),
            FluxCondition("FetchFailed", "True", "GitOperationFailed", "", ""),
        ]
        assert determine_ready_status(conds) == "not_ready"

    def test_failing_helm_release_with_retries_left(self):
        """helm-controller: Ready=False + Reconciling=ProgressingWithRetry."""
        conds = [
            FluxCondition("Reconciling", "True", "ProgressingWithRetry", "", ""),
            FluxCondition("Ready", "False", "InstallFailed", "", ""),
            FluxCondition("Released", "False", "InstallFailed", "", ""),
        ]
        assert determine_ready_status(conds) == "not_ready"

    def test_reconciling_with_ready_unknown_is_progressing(self):
        """Controllers set Ready=Unknown while a reconciliation is running."""
        conds = [
            FluxCondition("Reconciling", "True", "Progressing", "", ""),
            FluxCondition("Ready", "Unknown", "Progressing", "", ""),
        ]
        assert determine_ready_status(conds) == "progressing"

    def test_flux_operator_reconciling(self):
        """Flux Operator kinds use the same Ready/Reconciling pair."""
        conds = [
            FluxCondition("Reconciling", "True", "Progressing", "", ""),
            FluxCondition("Ready", "Unknown", "Progressing", "Reconciling", ""),
        ]
        assert determine_ready_status(conds) == "progressing"

    def test_flux_operator_failed(self):
        conds = [FluxCondition("Ready", "False", "ReconciliationFailed", "", "")]
        assert determine_ready_status(conds) == "not_ready"

    def test_stalled_without_ready_is_not_ready(self):
        """Stalled=True means the controller gave up until the object changes."""
        conds = [FluxCondition("Stalled", "True", "InvalidCELExpression", "", "")]
        assert determine_ready_status(conds) == "not_ready"

    def test_stalled_false_is_ignored(self):
        conds = [FluxCondition("Stalled", "False", "", "", "")]
        assert determine_ready_status(conds) == "unknown"

    def test_ready_wins_over_reconciling(self):
        conds = [
            FluxCondition("Ready", "True", "", "", ""),
            FluxCondition("Reconciling", "True", "", "", ""),
        ]
        assert determine_ready_status(conds) == "ready"

    def test_empty_conditions(self):
        assert determine_ready_status([]) == "unknown"


# --- parse_flux_resource: GitRepository ---

class TestParseGitRepository:
    def test_basic_parsing(self):
        raw = _make_raw_resource(
            kind="GitRepository",
            name="my-repo",
            namespace="flux-system",
            conditions=[_make_condition(status="True", reason="Succeeded", message="stored artifact")],
            spec={
                "url": "https://github.com/example/repo",
                "ref": {"branch": "main"},
                "interval": "5m",
                "suspend": False,
            },
            status_extra={
                "observedGeneration": 3,
                "artifact": {
                    "revision": "main@sha1:abc123",
                    "digest": "sha256:def456",
                },
            },
        )
        resource = parse_flux_resource(raw, "GitRepository", "Sources")
        assert resource.kind == "GitRepository"
        assert resource.name == "my-repo"
        assert resource.namespace == "flux-system"
        assert resource.category == "Sources"
        assert resource.ready_status == "ready"
        assert resource.message == "stored artifact"
        assert resource.suspend is False
        assert resource.observed_generation == 3
        # Primary attributes
        assert resource.extra_attributes["url"] == "https://github.com/example/repo"
        assert resource.extra_attributes["branch"] == "main"
        # Diagnostic attributes
        assert resource.diagnostic_attributes["artifact_revision"] == "main@sha1:abc123"
        assert resource.diagnostic_attributes["artifact_checksum"] == "sha256:def456"
        assert resource.diagnostic_attributes["interval"] == "5m"

    def test_summary_with_branch_and_url(self):
        raw = _make_raw_resource(
            kind="GitRepository",
            name="my-repo",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "url": "https://github.com/example/repo",
                "ref": {"branch": "main"},
            },
        )
        resource = parse_flux_resource(raw, "GitRepository", "Sources")
        assert "my-repo" in resource.extra_attributes["summary"]
        assert "main" in resource.extra_attributes["summary"]
        assert "https://github.com/example/repo" in resource.extra_attributes["summary"]

    def test_suspended_resource(self):
        raw = _make_raw_resource(
            spec={"suspend": True},
            conditions=[_make_condition(status="True")],
        )
        resource = parse_flux_resource(raw, "GitRepository", "Sources")
        assert resource.suspend is True
        assert resource.ready_status == "suspended"

    def test_progressing_resource(self):
        raw = _make_raw_resource(
            conditions=[
                _make_condition(cond_type="Reconciling", status="True"),
            ],
        )
        resource = parse_flux_resource(raw, "GitRepository", "Sources")
        assert resource.ready_status == "progressing"

    def test_empty_status(self):
        raw = _make_raw_resource(conditions=[])
        resource = parse_flux_resource(raw, "GitRepository", "Sources")
        assert resource.ready_status == "unknown"
        assert resource.message == ""
        assert resource.reason == ""


# --- parse_flux_resource: Kustomization ---

class TestParseKustomization:
    def test_basic_parsing(self):
        raw = _make_raw_resource(
            kind="Kustomization",
            name="my-kustomization",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "path": "./clusters/production",
                "prune": True,
                "interval": "10m",
                "sourceRef": {
                    "kind": "GitRepository",
                    "name": "my-repo",
                    "namespace": "flux-system",
                },
            },
            status_extra={
                "observedGeneration": 5,
                "lastAppliedRevision": "main@sha1:abc123",
                "lastAttemptedRevision": "main@sha1:abc123",
            },
        )
        resource = parse_flux_resource(raw, "Kustomization", "Deployments")
        assert resource.kind == "Kustomization"
        assert resource.name == "my-kustomization"
        assert resource.category == "Deployments"
        # Primary attributes
        assert resource.extra_attributes["path"] == "./clusters/production"
        assert resource.extra_attributes["prune"] is True
        assert resource.extra_attributes["source"] == "GitRepository/flux-system/my-repo"
        # Diagnostic attributes
        assert resource.diagnostic_attributes["interval"] == "10m"
        assert resource.diagnostic_attributes["last_applied_revision"] == "main@sha1:abc123"


# --- parse_flux_resource: HelmRelease ---

class TestParseHelmRelease:
    def test_basic_parsing(self):
        raw = _make_raw_resource(
            kind="HelmRelease",
            name="my-release",
            namespace="default",
            conditions=[_make_condition(status="True")],
            spec={
                "interval": "5m",
                "chart": {
                    "spec": {
                        "chart": "nginx",
                        "version": "1.0.0",
                        "sourceRef": {
                            "kind": "HelmRepository",
                            "name": "bitnami",
                        },
                    }
                },
            },
            status_extra={
                "observedGeneration": 2,
                "lastAttemptedRevision": "1.0.0",
                "history": [
                    {
                        "version": 3,
                        "status": "deployed",
                        "chartName": "nginx",
                        "chartVersion": "1.0.0",
                        "appVersion": "1.25.0",
                    },
                    {
                        "version": 2,
                        "status": "superseded",
                        "chartName": "nginx",
                        "chartVersion": "0.9.0",
                    },
                ],
            },
        )
        resource = parse_flux_resource(raw, "HelmRelease", "Deployments")
        assert resource.kind == "HelmRelease"
        assert resource.name == "my-release"
        assert resource.namespace == "default"
        assert resource.category == "Deployments"
        # Primary attributes
        assert resource.extra_attributes["chart_name"] == "nginx"
        assert resource.extra_attributes["chart_version"] == "1.0.0"
        assert resource.extra_attributes["source"] == "HelmRepository/bitnami"
        # Diagnostic attributes
        assert resource.diagnostic_attributes["last_applied_revision"] == "1.0.0"
        assert resource.diagnostic_attributes["last_release_revision"] == 3

    def test_source_ref_with_namespace(self):
        raw = _make_raw_resource(
            kind="HelmRelease",
            name="my-release",
            namespace="default",
            conditions=[_make_condition(status="True")],
            spec={
                "interval": "5m",
                "chart": {
                    "spec": {
                        "chart": "nginx",
                        "version": "1.0.0",
                        "sourceRef": {
                            "kind": "HelmRepository",
                            "name": "bitnami",
                            "namespace": "flux-system",
                        },
                    }
                },
            },
            status_extra={},
        )
        resource = parse_flux_resource(raw, "HelmRelease", "Deployments")
        # namespace present → Kind/namespace/name
        assert resource.extra_attributes["source"] == "HelmRepository/flux-system/bitnami"

    def test_source_ref_without_namespace(self):
        raw = _make_raw_resource(
            kind="HelmRelease",
            name="my-release",
            namespace="default",
            conditions=[_make_condition(status="True")],
            spec={
                "interval": "5m",
                "chart": {
                    "spec": {
                        "chart": "nginx",
                        "version": "1.0.0",
                        "sourceRef": {
                            "kind": "HelmRepository",
                            "name": "bitnami",
                        },
                    }
                },
            },
            status_extra={},
        )
        resource = parse_flux_resource(raw, "HelmRelease", "Deployments")
        # namespace absent → Kind/name
        assert resource.extra_attributes["source"] == "HelmRepository/bitnami"


# --- parse_flux_resource: HelmRepository ---

class TestParseHelmRepository:
    def test_basic_parsing(self):
        raw = _make_raw_resource(
            kind="HelmRepository",
            name="bitnami",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "url": "https://charts.bitnami.com/bitnami",
                "type": "default",
                "interval": "1h",
            },
            status_extra={
                "observedGeneration": 1,
                "artifact": {
                    "revision": "sha256:abc123",
                    "digest": "sha256:def456",
                },
            },
        )
        resource = parse_flux_resource(raw, "HelmRepository", "Sources")
        assert resource.kind == "HelmRepository"
        assert resource.category == "Sources"
        # Primary attributes
        assert resource.extra_attributes["url"] == "https://charts.bitnami.com/bitnami"
        assert resource.extra_attributes["repo_type"] == "default"
        # Diagnostic attributes
        assert resource.diagnostic_attributes["interval"] == "1h"
        assert resource.diagnostic_attributes["artifact_revision"] == "sha256:abc123"


# --- parse_flux_resource: HelmChart ---

class TestParseHelmChart:
    def test_basic_parsing(self):
        raw = _make_raw_resource(
            kind="HelmChart",
            name="flux-system-podinfo",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "chart": "podinfo",
                "version": "6.*",
                "interval": "5m",
                "sourceRef": {
                    "kind": "HelmRepository",
                    "name": "podinfo",
                    "namespace": "flux-system",
                },
            },
            status_extra={
                "observedGeneration": 1,
                "artifact": {
                    "revision": "6.5.0",
                    "digest": "sha256:abc123",
                },
            },
        )
        resource = parse_flux_resource(raw, "HelmChart", "Sources")
        assert resource.kind == "HelmChart"
        assert resource.category == "Sources"
        # Primary attributes
        assert resource.extra_attributes["chart"] == "podinfo"
        assert resource.extra_attributes["version"] == "6.*"
        assert resource.extra_attributes["source"] == "HelmRepository/flux-system/podinfo"
        # Diagnostic attributes
        assert resource.diagnostic_attributes["artifact_revision"] == "6.5.0"
        assert resource.diagnostic_attributes["interval"] == "5m"

    def test_summary(self):
        raw = _make_raw_resource(
            kind="HelmChart",
            name="traefik-traefik",
            namespace="traefik",
            conditions=[_make_condition(status="True")],
            spec={
                "chart": "traefik",
                "version": "38.0.2",
                "sourceRef": {"kind": "HelmRepository", "name": "traefik"},
            },
        )
        resource = parse_flux_resource(raw, "HelmChart", "Sources")
        assert resource.extra_attributes["summary"] == "traefik 38.0.2 from HelmRepository/traefik"


# --- parse_flux_resource: Bucket ---

class TestParseBucket:
    def test_basic_parsing(self):
        raw = _make_raw_resource(
            kind="Bucket",
            name="my-bucket",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "bucketName": "my-s3-bucket",
                "endpoint": "s3.amazonaws.com",
                "provider": "aws",
                "region": "us-east-1",
                "interval": "30m",
            },
            status_extra={
                "observedGeneration": 1,
                "artifact": {
                    "revision": "sha256:bucket123",
                    "digest": "sha256:bucketdigest",
                },
            },
        )
        resource = parse_flux_resource(raw, "Bucket", "Sources")
        assert resource.kind == "Bucket"
        assert resource.category == "Sources"
        # Primary attributes
        assert resource.extra_attributes["bucket_name"] == "my-s3-bucket"
        assert resource.extra_attributes["endpoint"] == "s3.amazonaws.com"
        assert resource.extra_attributes["provider"] == "aws"
        assert resource.extra_attributes["region"] == "us-east-1"
        # Diagnostic attributes
        assert resource.diagnostic_attributes["artifact_revision"] == "sha256:bucket123"
        assert resource.diagnostic_attributes["interval"] == "30m"


# --- parse_flux_resource: OCIRepository ---

class TestParseOCIRepository:
    def test_basic_parsing(self):
        raw = _make_raw_resource(
            kind="OCIRepository",
            name="my-oci",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "url": "oci://ghcr.io/my-org/my-manifests",
                "ref": {"tag": "latest", "semver": ">=1.0.0"},
                "interval": "10m",
            },
            status_extra={
                "observedGeneration": 2,
                "artifact": {
                    "revision": "latest@sha256:abc",
                    "digest": "sha256:def",
                },
            },
        )
        resource = parse_flux_resource(raw, "OCIRepository", "Sources")
        assert resource.kind == "OCIRepository"
        assert resource.category == "Sources"
        # Primary attributes
        assert resource.extra_attributes["url"] == "oci://ghcr.io/my-org/my-manifests"
        assert resource.extra_attributes["tag"] == "latest"
        assert resource.extra_attributes["semver"] == ">=1.0.0"
        # Diagnostic attributes
        assert resource.diagnostic_attributes["artifact_revision"] == "latest@sha256:abc"
        assert resource.diagnostic_attributes["interval"] == "10m"


# --- parse_flux_resource: FluxInstance ---

class TestParseFluxInstance:
    def test_basic_parsing(self):
        raw = _make_raw_resource(
            kind="FluxInstance",
            name="flux",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "distribution": {
                    "version": "2.x",
                    "registry": "ghcr.io/fluxcd",
                },
                "cluster": {"domain": "cluster.local"},
            },
            status_extra={
                "observedGeneration": 1,
                "lastAppliedRevision": "v2.3.0",
                "lastAttemptedRevision": "v2.3.0",
            },
        )
        resource = parse_flux_resource(raw, "FluxInstance", "Deployments")
        assert resource.kind == "FluxInstance"
        assert resource.category == "Deployments"
        # Primary attributes
        assert resource.extra_attributes["distribution_version"] == "2.x"
        assert resource.extra_attributes["distribution_registry"] == "ghcr.io/fluxcd"
        assert resource.extra_attributes["cluster_domain"] == "cluster.local"
        # Diagnostic attributes
        assert resource.diagnostic_attributes["last_applied_revision"] == "v2.3.0"


# --- parse_flux_resource: ResourceSet ---

class TestParseResourceSet:
    def test_basic_parsing(self):
        raw = _make_raw_resource(
            kind="ResourceSet",
            name="my-resource-set",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "inputsFrom": [
                    {
                        "apiVersion": "fluxcd.controlplane.io/v1",
                        "kind": "ResourceSetInputProvider",
                        "name": "my-inputs",
                    },
                ],
            },
        )
        raw["metadata"]["annotations"] = {
            "fluxcd.controlplane.io/reconcileEvery": "5m",
        }
        resource = parse_flux_resource(raw, "ResourceSet", "Deployments")
        assert resource.kind == "ResourceSet"
        assert resource.category == "Deployments"
        # Primary attributes: first named input provider
        assert resource.extra_attributes["source"] == "ResourceSetInputProvider/my-inputs"
        assert resource.extra_attributes["input_providers"] == [
            "ResourceSetInputProvider/my-inputs"
        ]
        assert resource.extra_attributes["summary"] == (
            "my-resource-set from ResourceSetInputProvider/my-inputs"
        )
        # The interval comes from the reconcileEvery annotation
        assert resource.diagnostic_attributes["interval"] == "5m"

    def test_interval_is_none_without_the_annotation(self):
        raw = _make_raw_resource(kind="ResourceSet", spec={"interval": "5m"})
        resource = parse_flux_resource(raw, "ResourceSet", "Deployments")
        assert resource.diagnostic_attributes["interval"] is None

    def test_selector_only_inputs(self):
        raw = _make_raw_resource(
            kind="ResourceSet",
            name="apps",
            spec={
                "inputsFrom": [
                    {
                        "kind": "ResourceSetInputProvider",
                        "selector": {"matchLabels": {"team": "a"}},
                    },
                ],
            },
        )
        resource = parse_flux_resource(raw, "ResourceSet", "Deployments")
        attrs = resource.extra_attributes
        assert attrs["input_providers"] == ["ResourceSetInputProvider (selector)"]
        assert attrs["source"] == ""
        assert attrs["source_ref_name"] == ""
        assert attrs["summary"] == "apps"

    def test_mixed_named_and_selector_inputs(self):
        raw = _make_raw_resource(
            kind="ResourceSet",
            spec={
                "inputsFrom": [
                    {"kind": "ResourceSetInputProvider", "selector": {}},
                    {"kind": "ResourceSetInputProvider", "name": "second"},
                    {"kind": "ResourceSetInputProvider", "name": "third"},
                ],
            },
        )
        attrs = parse_flux_resource(raw, "ResourceSet", "Deployments").extra_attributes
        assert attrs["input_providers"] == [
            "ResourceSetInputProvider (selector)",
            "ResourceSetInputProvider/second",
            "ResourceSetInputProvider/third",
        ]
        # The first *named* provider is the one linked to an HA entity
        assert attrs["source_ref_kind"] == "ResourceSetInputProvider"
        assert attrs["source_ref_name"] == "second"
        assert attrs["source_ref_namespace"] == ""

    def test_no_inputs(self):
        raw = _make_raw_resource(kind="ResourceSet", spec={"inputs": [{"a": "b"}]})
        attrs = parse_flux_resource(raw, "ResourceSet", "Deployments").extra_attributes
        assert attrs["input_providers"] is None
        assert attrs["source"] == ""


# --- parse_flux_resource: ArtifactGenerator ---

class TestParseArtifactGenerator:
    def test_basic_parsing(self):
        raw = _make_raw_resource(
            kind="ArtifactGenerator",
            name="my-generator",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "sources": [
                    {"alias": "app", "kind": "GitRepository", "name": "app-repo"},
                    {
                        "alias": "charts",
                        "kind": "OCIRepository",
                        "name": "charts",
                        "namespace": "shared",
                    },
                ],
                "artifacts": [
                    {"name": "frontend", "copy": [{"from": "@app/web/**", "to": "@artifact/"}]},
                    {"name": "backend", "copy": [{"from": "@app/api/**", "to": "@artifact/"}]},
                ],
            },
            status_extra={
                "observedSourcesDigest": "sha256:abc",
                "inventory": [
                    {
                        "kind": "ExternalArtifact",
                        "name": "frontend",
                        "namespace": "flux-system",
                        "digest": "sha256:1",
                        "filename": "1.tar.gz",
                    },
                    {
                        "kind": "ExternalArtifact",
                        "name": "backend",
                        "namespace": "flux-system",
                        "digest": "sha256:2",
                        "filename": "2.tar.gz",
                    },
                    # Managed namespaces are in the inventory too
                    {"kind": "Namespace", "name": "team-a"},
                ],
            },
        )
        resource = parse_flux_resource(raw, "ArtifactGenerator", "Sources")
        assert resource.kind == "ArtifactGenerator"
        assert resource.category == "Sources"
        # Primary attributes
        assert resource.extra_attributes["sources"] == [
            "GitRepository/app-repo",
            "OCIRepository/shared/charts",
        ]
        assert resource.extra_attributes["artifacts"] == ["frontend", "backend"]
        assert resource.extra_attributes["summary"] == "my-generator"
        # Only the generated ExternalArtifacts are counted, not the Namespace
        assert resource.diagnostic_attributes["artifact_count"] == 2

    def test_empty_generator(self):
        raw = _make_raw_resource(kind="ArtifactGenerator", name="empty")
        resource = parse_flux_resource(raw, "ArtifactGenerator", "Sources")
        assert resource.extra_attributes["sources"] is None
        assert resource.extra_attributes["artifacts"] is None
        assert resource.diagnostic_attributes["artifact_count"] == 0


# --- parse_flux_resource: ExternalArtifact ---

class TestParseExternalArtifact:
    def test_basic_parsing(self):
        raw = _make_raw_resource(
            kind="ExternalArtifact",
            name="my-ext-artifact",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "sourceRef": {
                    "apiVersion": "source.extensions.fluxcd.io/v1beta1",
                    "kind": "ArtifactGenerator",
                    "name": "my-generator",
                },
            },
            status_extra={
                "artifact": {
                    "revision": "ext-rev",
                    "digest": "sha256:ext",
                    "url": "http://source-watcher.flux-system.svc/x.tar.gz",
                },
            },
        )
        resource = parse_flux_resource(raw, "ExternalArtifact", "Sources")
        assert resource.kind == "ExternalArtifact"
        assert resource.category == "Sources"
        # Primary attributes: the object that produces the artifact
        attrs = resource.extra_attributes
        assert attrs["source"] == "ArtifactGenerator/my-generator"
        assert attrs["source_ref_kind"] == "ArtifactGenerator"
        assert attrs["source_ref_name"] == "my-generator"
        assert attrs["source_ref_namespace"] == ""
        assert attrs["summary"] == "my-ext-artifact from ArtifactGenerator/my-generator"
        assert "url" not in attrs
        # Diagnostic attributes
        assert resource.diagnostic_attributes["artifact_revision"] == "ext-rev"
        assert resource.diagnostic_attributes["artifact_checksum"] == "sha256:ext"
        assert "interval" not in resource.diagnostic_attributes

    def test_without_source_ref(self):
        """spec.sourceRef is optional; a third-party controller may omit it."""
        raw = {
            "metadata": {"name": "third-party", "namespace": "apps"},
            "status": {"artifact": {"revision": "v1"}},
        }
        resource = parse_flux_resource(raw, "ExternalArtifact", "Sources")
        assert resource.extra_attributes["source"] == ""
        assert resource.extra_attributes["summary"] == "third-party"
        assert resource.diagnostic_attributes["artifact_revision"] == "v1"


# --- parse_flux_resource: ResourceSetInputProvider ---

class TestParseResourceSetInputProvider:
    def test_basic_parsing(self):
        raw = _make_raw_resource(
            kind="ResourceSetInputProvider",
            name="my-provider",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "type": "GitHubPullRequest",
                "url": "https://github.com/org/repo",
                "filter": {"labels": ["deploy/preview"]},
            },
            status_extra={
                "exportedInputs": [{"id": "1"}, {"id": "2"}, {"id": "3"}],
                "lastExportedRevision": "sha256:abc",
            },
        )
        resource = parse_flux_resource(raw, "ResourceSetInputProvider", "Sources")
        assert resource.kind == "ResourceSetInputProvider"
        assert resource.category == "Sources"
        attrs = resource.extra_attributes
        assert attrs["provider_type"] == "GitHubPullRequest"
        assert attrs["url"] == "https://github.com/org/repo"
        assert attrs["exported_inputs"] == 3
        assert attrs["summary"] == (
            "my-provider (GitHubPullRequest) from https://github.com/org/repo"
        )

    def test_static_provider(self):
        """A Static provider has no url and may not have exported anything yet."""
        raw = _make_raw_resource(
            kind="ResourceSetInputProvider",
            name="static",
            spec={"type": "Static", "defaultValues": {"a": "b"}},
        )
        attrs = parse_flux_resource(
            raw, "ResourceSetInputProvider", "Sources"
        ).extra_attributes
        assert attrs["provider_type"] == "Static"
        assert attrs["url"] == ""
        assert attrs["exported_inputs"] is None
        assert attrs["summary"] == "static (Static)"


# --- Edge cases ---

class TestEdgeCases:
    def test_completely_empty_resource(self):
        """A resource with no metadata, spec, or status should not crash."""
        resource = parse_flux_resource({}, "GitRepository", "Sources")
        assert resource.kind == "GitRepository"
        assert resource.name == ""
        assert resource.namespace == ""
        assert resource.category == "Sources"
        assert resource.ready_status == "unknown"
        assert resource.conditions == []

    def test_unknown_kind(self):
        """An unknown kind should still parse common fields."""
        raw = _make_raw_resource(
            name="something",
            namespace="default",
            conditions=[_make_condition(status="True")],
        )
        resource = parse_flux_resource(raw, "UnknownKind", "Sources")
        assert resource.kind == "UnknownKind"
        assert resource.ready_status == "ready"
        assert resource.extra_attributes == {}

    def test_not_ready_with_message(self):
        """A not-ready resource should expose the failure message."""
        raw = _make_raw_resource(
            conditions=[
                _make_condition(
                    status="False",
                    reason="ArtifactFailed",
                    message="failed to fetch: timeout",
                )
            ]
        )
        resource = parse_flux_resource(raw, "GitRepository", "Sources")
        assert resource.ready_status == "not_ready"
        assert resource.reason == "ArtifactFailed"
        assert resource.message == "failed to fetch: timeout"

    def test_default_category_is_empty_string(self):
        """When no category is provided, it defaults to empty string."""
        raw = _make_raw_resource(conditions=[_make_condition(status="True")])
        resource = parse_flux_resource(raw, "GitRepository")
        assert resource.category == ""

    def test_suspended_overrides_ready(self):
        """Suspended flag overrides the Ready=True condition status."""
        raw = _make_raw_resource(
            spec={"suspend": True},
            conditions=[_make_condition(status="True")],
        )
        resource = parse_flux_resource(raw, "GitRepository", "Sources")
        assert resource.ready_status == "suspended"
        assert resource.suspend is True

    def test_reconcile_time_from_ready_condition(self):
        """reconcile_time should match the Ready condition's lastTransitionTime."""
        raw = _make_raw_resource(
            conditions=[
                _make_condition(
                    status="True",
                    last_transition_time="2026-02-08T01:22:37Z",
                )
            ]
        )
        resource = parse_flux_resource(raw, "GitRepository", "Sources")
        assert resource.reconcile_time == "2026-02-08T01:22:37Z"


# ---------------------------------------------------------------------------
# FluxCD controller component parsing
# ---------------------------------------------------------------------------


def _make_deployment(
    name: str = "source-controller",
    namespace: str = "flux-system",
    desired_replicas: int = 1,
    ready_replicas: int | None = 1,
    available_replicas: int | None = 1,
    observed_generation: int | None = 3,
    conditions: list[dict] | None = None,
    image: str = "ghcr.io/fluxcd/source-controller:v1.4.1",
) -> dict:
    """Build a minimal raw Kubernetes Deployment dict for tests."""
    status: dict = {"observedGeneration": observed_generation}
    if ready_replicas is not None:
        status["readyReplicas"] = ready_replicas
    if available_replicas is not None:
        status["availableReplicas"] = available_replicas
    if conditions is not None:
        status["conditions"] = conditions
    return {
        "metadata": {"name": name, "namespace": namespace},
        "spec": {
            "replicas": desired_replicas,
            "template": {
                "spec": {
                    "containers": [{"name": "manager", "image": image}]
                }
            },
        },
        "status": status,
    }


class TestParseControllerDeployment:
    def test_ready_controller(self):
        raw = _make_deployment(
            conditions=[
                {
                    "type": "Available",
                    "status": "True",
                    "reason": "MinimumReplicasAvailable",
                    "message": "Deployment has minimum availability.",
                    "lastTransitionTime": "2026-03-01T10:00:00Z",
                },
                {
                    "type": "Progressing",
                    "status": "True",
                    "reason": "NewReplicaSetAvailable",
                    "message": "Deployment rolled out.",
                    "lastTransitionTime": "2026-03-01T10:00:00Z",
                },
            ]
        )
        resource = parse_controller_deployment(raw)

        assert resource.kind == "ControllerComponent"
        assert resource.name == "source-controller"
        assert resource.namespace == "flux-system"
        assert resource.category == "Controllers"
        assert resource.ready_status == "ready"
        assert resource.suspend is False
        assert resource.observed_generation == 3
        assert resource.extra_attributes["desired_replicas"] == 1
        assert resource.extra_attributes["ready_replicas"] == 1
        assert resource.extra_attributes["available_replicas"] == 1
        assert resource.extra_attributes["version"] == "v1.4.1"

    def test_version_extracted_from_image(self):
        raw = _make_deployment(image="ghcr.io/fluxcd/helm-controller:v0.37.0")
        resource = parse_controller_deployment(raw)
        assert resource.extra_attributes["version"] == "v0.37.0"

    def test_no_version_when_no_tag(self):
        raw = _make_deployment(image="ghcr.io/fluxcd/source-controller")
        resource = parse_controller_deployment(raw)
        assert "version" not in resource.extra_attributes

    def test_degraded_when_some_replicas_missing(self):
        raw = _make_deployment(
            desired_replicas=3,
            ready_replicas=1,
            available_replicas=1,
        )
        resource = parse_controller_deployment(raw)
        assert resource.ready_status == "degraded"

    def test_not_ready_when_no_replicas_available(self):
        raw = _make_deployment(
            desired_replicas=1,
            ready_replicas=0,
            available_replicas=0,
        )
        resource = parse_controller_deployment(raw)
        assert resource.ready_status == "not_ready"

    def test_progressing_during_rollout(self):
        raw = _make_deployment(
            desired_replicas=1,
            ready_replicas=0,
            available_replicas=0,
            conditions=[
                {
                    "type": "Progressing",
                    "status": "True",
                    "reason": "ReplicaSetUpdated",
                    "message": "Updating replica set.",
                    "lastTransitionTime": "2026-03-01T10:00:00Z",
                }
            ],
        )
        resource = parse_controller_deployment(raw)
        assert resource.ready_status == "progressing"

    def test_unknown_when_desired_is_zero(self):
        raw = _make_deployment(desired_replicas=0, ready_replicas=0, available_replicas=0)
        resource = parse_controller_deployment(raw)
        assert resource.ready_status == "unknown"

    def test_message_and_reason_from_available_condition(self):
        raw = _make_deployment(
            conditions=[
                {
                    "type": "Available",
                    "status": "True",
                    "reason": "MinimumReplicasAvailable",
                    "message": "Deployment has minimum availability.",
                    "lastTransitionTime": "2026-03-14T12:00:00Z",
                }
            ]
        )
        resource = parse_controller_deployment(raw)
        assert resource.reason == "MinimumReplicasAvailable"
        assert resource.message == "Deployment has minimum availability."
        assert resource.reconcile_time == "2026-03-14T12:00:00Z"

    def test_flux_conditions_converted(self):
        raw = _make_deployment(
            conditions=[
                {
                    "type": "Available",
                    "status": "True",
                    "reason": "MinimumReplicasAvailable",
                    "message": "ok",
                    "lastTransitionTime": "2026-03-14T12:00:00Z",
                }
            ]
        )
        resource = parse_controller_deployment(raw)
        assert len(resource.conditions) == 1
        cond = resource.conditions[0]
        assert cond.type == "Available"
        assert cond.status == "True"
        assert cond.reason == "MinimumReplicasAvailable"

    def test_empty_deployment(self):
        """A completely empty deployment dict should not crash."""
        resource = parse_controller_deployment({})
        assert resource.kind == "ControllerComponent"
        assert resource.name == ""
        assert resource.namespace == ""
        # No spec.replicas → defaults to 1; no ready replicas → not_ready
        assert resource.ready_status == "not_ready"
        assert resource.conditions == []

    def test_no_containers_no_version(self):
        raw = _make_deployment()
        raw["spec"]["template"]["spec"]["containers"] = []
        resource = parse_controller_deployment(raw)
        assert "version" not in resource.extra_attributes


# ---------------------------------------------------------------------------
# Normalized source/chart ref fields
# ---------------------------------------------------------------------------

class TestNormalizedSourceRefFields:
    """Verify that normalized source_ref_* fields are present for all resource
    types that carry a sourceRef or equivalent reference.

    The human-readable 'source' attribute must be preserved alongside these
    new fields so that backward compatibility is maintained.
    """

    def test_kustomization_source_ref_fields(self):
        raw = _make_raw_resource(
            kind="Kustomization",
            name="apps",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "sourceRef": {
                    "kind": "GitRepository",
                    "name": "my-repo",
                    "namespace": "flux-system",
                },
                "path": "./apps",
                "interval": "10m",
            },
        )
        resource = parse_flux_resource(raw, "Kustomization", "Deployments")
        attrs = resource.extra_attributes
        # Human-readable attribute must still be present
        assert attrs["source"] == "GitRepository/flux-system/my-repo"
        # Normalized fields
        assert attrs["source_ref_kind"] == "GitRepository"
        assert attrs["source_ref_name"] == "my-repo"
        assert attrs["source_ref_namespace"] == "flux-system"

    def test_kustomization_source_ref_empty_when_absent(self):
        """No sourceRef → normalized fields should be empty strings."""
        raw = _make_raw_resource(kind="Kustomization", name="apps", namespace="flux-system")
        resource = parse_flux_resource(raw, "Kustomization", "Deployments")
        attrs = resource.extra_attributes
        assert attrs.get("source_ref_kind", "") == ""
        assert attrs.get("source_ref_name", "") == ""
        assert attrs.get("source_ref_namespace", "") == ""

    def test_helm_chart_source_ref_fields(self):
        raw = _make_raw_resource(
            kind="HelmChart",
            name="flux-system-podinfo",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "chart": "podinfo",
                "version": "6.*",
                "interval": "5m",
                "sourceRef": {
                    "kind": "HelmRepository",
                    "name": "podinfo",
                    "namespace": "flux-system",
                },
            },
        )
        resource = parse_flux_resource(raw, "HelmChart", "Sources")
        attrs = resource.extra_attributes
        # Human-readable attribute must still be present
        assert attrs["source"] == "HelmRepository/flux-system/podinfo"
        # Normalized fields
        assert attrs["source_ref_kind"] == "HelmRepository"
        assert attrs["source_ref_name"] == "podinfo"
        assert attrs["source_ref_namespace"] == "flux-system"

    def test_helm_release_source_ref_fields(self):
        raw = _make_raw_resource(
            kind="HelmRelease",
            name="my-release",
            namespace="default",
            conditions=[_make_condition(status="True")],
            spec={
                "interval": "5m",
                "chart": {
                    "spec": {
                        "chart": "nginx",
                        "version": "1.0.0",
                        "sourceRef": {
                            "kind": "HelmRepository",
                            "name": "bitnami",
                            "namespace": "flux-system",
                        },
                    }
                },
            },
        )
        resource = parse_flux_resource(raw, "HelmRelease", "Deployments")
        attrs = resource.extra_attributes
        # Human-readable attribute must still be present
        assert attrs["source"] == "HelmRepository/flux-system/bitnami"
        # Normalized fields
        assert attrs["source_ref_kind"] == "HelmRepository"
        assert attrs["source_ref_name"] == "bitnami"
        assert attrs["source_ref_namespace"] == "flux-system"
        # No chartRef → chart_ref fields should be empty
        assert attrs.get("chart_ref_kind", "") == ""
        assert attrs.get("chart_ref_name", "") == ""
        assert attrs.get("chart_ref_namespace", "") == ""

    def test_helm_release_chart_ref_fields(self):
        """HelmRelease with spec.chartRef (Flux v2.3+ style) should populate
        chart_ref_* fields and leave source_ref_* empty."""
        raw = _make_raw_resource(
            kind="HelmRelease",
            name="my-release",
            namespace="default",
            conditions=[_make_condition(status="True")],
            spec={
                "interval": "5m",
                "chartRef": {
                    "kind": "HelmChart",
                    "name": "my-helmchart",
                    "namespace": "flux-system",
                },
            },
        )
        resource = parse_flux_resource(raw, "HelmRelease", "Deployments")
        attrs = resource.extra_attributes
        # chart_ref fields populated
        assert attrs["chart_ref_kind"] == "HelmChart"
        assert attrs["chart_ref_name"] == "my-helmchart"
        assert attrs["chart_ref_namespace"] == "flux-system"
        # source_ref fields empty (no spec.chart.spec.sourceRef)
        assert attrs.get("source_ref_kind", "") == ""
        assert attrs.get("source_ref_name", "") == ""

    def test_resource_set_source_ref_fields(self):
        raw = _make_raw_resource(
            kind="ResourceSet",
            name="my-set",
            namespace="flux-system",
            conditions=[_make_condition(status="True")],
            spec={
                "inputsFrom": [
                    {"kind": "ResourceSetInputProvider", "name": "my-provider"},
                ],
            },
        )
        resource = parse_flux_resource(raw, "ResourceSet", "Deployments")
        attrs = resource.extra_attributes
        assert attrs["source"] == "ResourceSetInputProvider/my-provider"
        assert attrs["source_ref_kind"] == "ResourceSetInputProvider"
        assert attrs["source_ref_name"] == "my-provider"
        # inputsFrom entries have no namespace: providers share the namespace
        assert attrs["source_ref_namespace"] == ""

    def test_external_artifact_source_ref_fields(self):
        raw = _make_raw_resource(
            kind="ExternalArtifact",
            name="frontend",
            namespace="apps",
            spec={
                "sourceRef": {
                    "kind": "ArtifactGenerator",
                    "name": "split",
                    "namespace": "flux-system",
                },
            },
        )
        attrs = parse_flux_resource(raw, "ExternalArtifact", "Sources").extra_attributes
        assert attrs["source"] == "ArtifactGenerator/flux-system/split"
        assert attrs["source_ref_kind"] == "ArtifactGenerator"
        assert attrs["source_ref_name"] == "split"
        assert attrs["source_ref_namespace"] == "flux-system"

    def test_resource_set_input_provider_has_no_source_ref(self):
        """A ResourceSetInputProvider points at a URL, not at another resource."""
        raw = _make_raw_resource(
            kind="ResourceSetInputProvider",
            name="my-provider",
            spec={"type": "OCIArtifactTag", "url": "oci://ghcr.io/org/app"},
        )
        attrs = parse_flux_resource(
            raw, "ResourceSetInputProvider", "Sources"
        ).extra_attributes
        assert "source_ref_kind" not in attrs
        assert "source" not in attrs


# --- HelmRelease: status.history (helm.toolkit.fluxcd.io/v2) ---

def _snapshot(version: int, status: str, chart_version: str, name: str = "podinfo") -> dict:
    return {
        "version": version,
        "status": status,
        "chartName": name,
        "chartVersion": chart_version,
        "appVersion": chart_version,
    }


def _chart_ref_release(history: list[dict] | None, **status_extra) -> dict:
    """A HelmRelease that points at an OCIRepository with spec.chartRef."""
    status = dict(status_extra)
    if history is not None:
        status["history"] = history
    return _make_raw_resource(
        kind="HelmRelease",
        name="podinfo",
        namespace="apps",
        spec={
            "interval": "10m",
            "chartRef": {"kind": "OCIRepository", "name": "podinfo-chart"},
        },
        status_extra=status,
    )


class TestHelmReleaseHistory:
    def test_chart_ref_release_takes_name_and_version_from_history(self):
        raw = _chart_ref_release(
            [_snapshot(2, "deployed", "6.9.0"), _snapshot(1, "superseded", "6.8.0")],
            lastAttemptedRevision="6.9.0+abc",
        )
        resource = parse_flux_resource(raw, "HelmRelease", "Deployments")
        attrs = resource.extra_attributes
        assert attrs["chart_name"] == "podinfo"
        assert attrs["chart_version"] == "6.9.0"
        assert attrs["chart_ref_kind"] == "OCIRepository"
        assert attrs["chart_ref_name"] == "podinfo-chart"
        assert attrs["summary"] == "podinfo 6.9.0"
        diag = resource.diagnostic_attributes
        assert diag["last_applied_revision"] == "6.9.0"
        assert diag["last_attempted_revision"] == "6.9.0+abc"
        assert diag["last_release_revision"] == 2

    def test_history_order_does_not_matter(self):
        raw = _chart_ref_release(
            [_snapshot(1, "superseded", "6.8.0"), _snapshot(2, "deployed", "6.9.0")]
        )
        diag = parse_flux_resource(raw, "HelmRelease", "Deployments").diagnostic_attributes
        assert diag["last_applied_revision"] == "6.9.0"
        assert diag["last_release_revision"] == 2

    def test_failed_upgrade_keeps_the_previous_release_as_applied(self):
        """The newest snapshot failed; the one before it is still installed."""
        raw = _chart_ref_release(
            [_snapshot(3, "failed", "7.0.0"), _snapshot(2, "deployed", "6.9.0")]
        )
        resource = parse_flux_resource(raw, "HelmRelease", "Deployments")
        assert resource.extra_attributes["chart_version"] == "6.9.0"
        assert resource.diagnostic_attributes["last_applied_revision"] == "6.9.0"
        assert resource.diagnostic_attributes["last_release_revision"] == 3

    def test_rollback_is_the_deployed_release(self):
        raw = _chart_ref_release(
            [
                _snapshot(4, "deployed", "6.9.0"),  # rollback
                _snapshot(3, "failed", "7.0.0"),
                _snapshot(2, "superseded", "6.9.0"),
            ]
        )
        diag = parse_flux_resource(raw, "HelmRelease", "Deployments").diagnostic_attributes
        assert diag["last_applied_revision"] == "6.9.0"
        assert diag["last_release_revision"] == 4

    def test_failed_first_install_has_no_applied_revision(self):
        raw = _chart_ref_release([_snapshot(1, "failed", "6.9.0")])
        resource = parse_flux_resource(raw, "HelmRelease", "Deployments")
        # The name is known from the attempt, but nothing is deployed
        assert resource.extra_attributes["chart_name"] == "podinfo"
        assert resource.extra_attributes["chart_version"] == ""
        assert resource.diagnostic_attributes["last_applied_revision"] == ""
        assert resource.diagnostic_attributes["last_release_revision"] == 1

    def test_uninstalled_release_has_no_applied_revision(self):
        raw = _chart_ref_release([_snapshot(1, "uninstalled", "6.9.0")])
        diag = parse_flux_resource(raw, "HelmRelease", "Deployments").diagnostic_attributes
        assert diag["last_applied_revision"] == ""

    def test_empty_history(self):
        for history in ([], None):
            raw = _chart_ref_release(history)
            resource = parse_flux_resource(raw, "HelmRelease", "Deployments")
            assert resource.extra_attributes["chart_name"] == ""
            assert resource.extra_attributes["chart_version"] == ""
            assert resource.diagnostic_attributes["last_applied_revision"] == ""
            assert resource.diagnostic_attributes["last_release_revision"] is None

    def test_legacy_last_applied_revision_is_used_without_history(self):
        """An old cluster served through the version fallback (v2beta1 shape)."""
        raw = _chart_ref_release(None, lastAppliedRevision="6.5.3", lastReleaseRevision=4)
        diag = parse_flux_resource(raw, "HelmRelease", "Deployments").diagnostic_attributes
        assert diag["last_applied_revision"] == "6.5.3"
        assert diag["last_release_revision"] == 4

    def test_legacy_last_applied_revision_is_ignored_when_history_exists(self):
        raw = _chart_ref_release(
            [_snapshot(1, "failed", "7.0.0")], lastAppliedRevision="6.5.3"
        )
        diag = parse_flux_resource(raw, "HelmRelease", "Deployments").diagnostic_attributes
        assert diag["last_applied_revision"] == ""

    def test_deprecated_last_release_revision_is_used_without_history(self):
        raw = _chart_ref_release(None, lastReleaseRevision=7)
        diag = parse_flux_resource(raw, "HelmRelease", "Deployments").diagnostic_attributes
        assert diag["last_release_revision"] == 7

    def test_spec_chart_wins_over_history(self):
        """An inline chart spec keeps reporting the name and version it asks for."""
        raw = _make_raw_resource(
            kind="HelmRelease",
            spec={
                "chart": {
                    "spec": {
                        "chart": "nginx",
                        "version": "1.x",
                        "sourceRef": {"kind": "HelmRepository", "name": "bitnami"},
                    }
                },
            },
            status_extra={"history": [_snapshot(1, "deployed", "1.4.2", name="nginx")]},
        )
        resource = parse_flux_resource(raw, "HelmRelease", "Deployments")
        assert resource.extra_attributes["chart_version"] == "1.x"
        assert resource.diagnostic_attributes["last_applied_revision"] == "1.4.2"

    def test_spec_chart_without_version_uses_the_deployed_version(self):
        raw = _make_raw_resource(
            kind="HelmRelease",
            spec={
                "chart": {
                    "spec": {
                        "chart": "nginx",
                        "sourceRef": {"kind": "HelmRepository", "name": "bitnami"},
                    }
                },
            },
            status_extra={"history": [_snapshot(1, "deployed", "1.4.2", name="nginx")]},
        )
        attrs = parse_flux_resource(raw, "HelmRelease", "Deployments").extra_attributes
        assert attrs["chart_version"] == "1.4.2"

    def test_malformed_history_does_not_crash(self):
        raw = _chart_ref_release(["oops", {"version": "x", "status": "deployed"}, None])
        resource = parse_flux_resource(raw, "HelmRelease", "Deployments")
        assert resource.diagnostic_attributes["last_applied_revision"] == ""


# --- parse_flux_resource: failures are not hidden behind "progressing" ---

class TestFailingResourceStatus:
    def test_failing_kustomization_is_not_ready(self):
        raw = _make_raw_resource(
            kind="Kustomization",
            conditions=[
                _make_condition(
                    cond_type="Reconciling", status="True", reason="ProgressingWithRetry"
                ),
                _make_condition(
                    status="False", reason="BuildFailed", message="kustomize build failed"
                ),
            ],
        )
        resource = parse_flux_resource(raw, "Kustomization", "Deployments")
        assert resource.ready_status == "not_ready"
        assert resource.reason == "BuildFailed"
        assert resource.message == "kustomize build failed"

    def test_stalled_resource_is_not_ready(self):
        raw = _make_raw_resource(
            kind="ResourceSet",
            conditions=[
                _make_condition(cond_type="Stalled", status="True", reason="BuildFailed"),
            ],
        )
        resource = parse_flux_resource(raw, "ResourceSet", "Deployments")
        assert resource.ready_status == "not_ready"

    def test_suspended_still_overrides_a_failure(self):
        raw = _make_raw_resource(
            kind="Kustomization",
            spec={"suspend": True},
            conditions=[_make_condition(status="False", reason="BuildFailed")],
        )
        resource = parse_flux_resource(raw, "Kustomization", "Deployments")
        assert resource.ready_status == "suspended"


# ---------------------------------------------------------------------------
# Automation kinds (image.toolkit.fluxcd.io/v1, notification.toolkit.fluxcd.io/v1)
# Fixtures follow the Flux v2.10.2 CRDs.
# ---------------------------------------------------------------------------

_READY = {
    "type": "Ready",
    "status": "True",
    "reason": "Succeeded",
    "message": "ok",
    "lastTransitionTime": "2026-12-20T10:00:00Z",
}


def _raw(name, spec=None, status=None, namespace="flux-system", annotations=None):
    metadata = {"name": name, "namespace": namespace}
    if annotations is not None:
        metadata["annotations"] = annotations
    return {"metadata": metadata, "spec": spec or {}, "status": status or {}}


class TestImageRepository:
    def test_full(self):
        raw = _raw(
            "podinfo",
            spec={"image": "ghcr.io/stefanprodan/podinfo", "interval": "5m", "provider": "generic"},
            status={
                "canonicalImageName": "ghcr.io/stefanprodan/podinfo",
                "lastScanResult": {
                    "tagCount": 42,
                    "scanTime": "2026-12-20T10:00:00Z",
                    "latestTags": ["6.5.4", "6.5.3"],
                    "revision": "sha256:abc",
                },
                "observedGeneration": 3,
                "conditions": [_READY],
            },
        )
        r = parse_flux_resource(raw, "ImageRepository", "Automation")
        assert r.ready_status == "ready"
        assert r.category == "Automation"
        assert r.extra_attributes["image"] == "ghcr.io/stefanprodan/podinfo"
        assert r.extra_attributes["canonical_image_name"] == "ghcr.io/stefanprodan/podinfo"
        assert r.extra_attributes["latest_tags"] == ["6.5.4", "6.5.3"]
        assert r.diagnostic_attributes == {
            "interval": "5m",
            "tag_count": 42,
            "last_scan_time": "2026-12-20T10:00:00Z",
        }
        assert r.extra_attributes["summary"] == "podinfo: 42 tags from ghcr.io/stefanprodan/podinfo"

    def test_before_first_scan(self):
        r = parse_flux_resource(_raw("podinfo", spec={"image": "nginx"}), "ImageRepository")
        assert r.ready_status == "unknown"
        assert r.extra_attributes["provider"] == "generic"
        assert r.extra_attributes["latest_tags"] is None
        assert r.diagnostic_attributes["tag_count"] is None
        assert r.extra_attributes["summary"] == "podinfo from nginx"

    def test_suspended(self):
        r = parse_flux_resource(_raw("p", spec={"suspend": True}), "ImageRepository")
        assert r.ready_status == "suspended"


class TestImagePolicy:
    def test_semver_with_latest_and_previous(self):
        raw = _raw(
            "podinfo",
            spec={
                "imageRepositoryRef": {"name": "podinfo"},
                "policy": {"semver": {"range": ">=6.0.0"}},
            },
            status={
                "latestRef": {"name": "ghcr.io/stefanprodan/podinfo", "tag": "6.5.4"},
                "observedPreviousRef": {"name": "ghcr.io/stefanprodan/podinfo", "tag": "6.5.3"},
                "conditions": [_READY],
            },
        )
        r = parse_flux_resource(raw, "ImagePolicy", "Automation")
        a = r.extra_attributes
        assert a["latest_image"] == "ghcr.io/stefanprodan/podinfo:6.5.4"
        assert a["latest_tag"] == "6.5.4"
        assert a["previous_tag"] == "6.5.3"
        assert a["policy"] == "semver >=6.0.0"
        assert a["image_repository"] == "ImageRepository/podinfo"
        assert a["source_ref_kind"] == "ImageRepository"
        assert a["source_ref_name"] == "podinfo"
        assert a["source_ref_namespace"] == ""
        assert r.diagnostic_attributes == {"latest_tag": "6.5.4"}
        assert a["summary"] == "podinfo → 6.5.4"

    def test_digest_and_cross_namespace_repository(self):
        raw = _raw(
            "app",
            spec={
                "imageRepositoryRef": {"name": "app", "namespace": "images"},
                "policy": {"numerical": {"order": "desc"}},
                "digestReflectionPolicy": "Always",
            },
            status={"latestRef": {"name": "reg/app", "tag": "42", "digest": "sha256:abc"}},
        )
        a = parse_flux_resource(raw, "ImagePolicy").extra_attributes
        assert a["latest_image"] == "reg/app:42@sha256:abc"
        assert a["policy"] == "numerical desc"
        assert a["image_repository"] == "ImageRepository/images/app"
        assert a["source_ref_namespace"] == "images"

    def test_alphabetical_defaults_to_asc(self):
        raw = _raw("a", spec={"policy": {"alphabetical": {}}})
        assert parse_flux_resource(raw, "ImagePolicy").extra_attributes["policy"] == "alphabetical asc"

    def test_no_result_yet(self):
        a = parse_flux_resource(_raw("app"), "ImagePolicy").extra_attributes
        assert a["latest_image"] == ""
        assert a["latest_tag"] == ""
        assert a["source_ref_kind"] == ""
        assert a["summary"] == "app"


class TestImageUpdateAutomation:
    def test_push_branch(self):
        raw = _raw(
            "apps",
            spec={
                "interval": "30m",
                "sourceRef": {"kind": "GitRepository", "name": "fleet"},
                "git": {
                    "checkout": {"ref": {"branch": "main"}},
                    "push": {"branch": "image-updates"},
                    "commit": {"author": {"email": "flux@example.com"}},
                },
                "update": {"path": "./clusters/prod", "strategy": "Setters"},
            },
            status={
                "lastAutomationRunTime": "2026-12-20T10:00:00Z",
                "lastPushCommit": "0123456789abcdef",
                "lastPushTime": "2026-12-20T09:00:00Z",
                "conditions": [_READY],
            },
        )
        r = parse_flux_resource(raw, "ImageUpdateAutomation", "Automation")
        a = r.extra_attributes
        assert a["source"] == "GitRepository/fleet"
        assert a["source_ref_kind"] == "GitRepository"
        assert a["source_ref_name"] == "fleet"
        assert a["checkout_branch"] == "main"
        assert a["push_branch"] == "image-updates"
        assert a["push_refspec"] == ""
        assert a["update_path"] == "./clusters/prod"
        assert r.diagnostic_attributes == {
            "interval": "30m",
            "last_automation_run_time": "2026-12-20T10:00:00Z",
            "last_push_commit": "0123456789abcdef",
            "last_push_time": "2026-12-20T09:00:00Z",
        }
        assert a["summary"] == "apps pushes to image-updates from GitRepository/fleet"

    def test_source_kind_defaults_to_git_repository(self):
        raw = _raw("apps", spec={"sourceRef": {"name": "fleet", "namespace": "flux-system"}})
        a = parse_flux_resource(raw, "ImageUpdateAutomation").extra_attributes
        assert a["source_ref_kind"] == "GitRepository"
        assert a["source"] == "GitRepository/flux-system/fleet"

    def test_inherited_checkout_names_no_branch(self):
        """No checkout or push branch: the GitRepository's ref is used, unknown here."""
        raw = _raw("apps", spec={"sourceRef": {"kind": "GitRepository", "name": "fleet"}, "git": {}})
        a = parse_flux_resource(raw, "ImageUpdateAutomation").extra_attributes
        assert a["checkout_branch"] == ""
        assert a["push_branch"] == ""
        assert a["summary"] == "apps from GitRepository/fleet"

    def test_checkout_branch_is_the_push_target_without_push_settings(self):
        raw = _raw(
            "apps",
            spec={
                "sourceRef": {"kind": "GitRepository", "name": "fleet"},
                "git": {"checkout": {"ref": {"branch": "main"}}},
            },
        )
        a = parse_flux_resource(raw, "ImageUpdateAutomation").extra_attributes
        assert a["push_branch"] == ""
        assert a["summary"] == "apps pushes to main from GitRepository/fleet"

    def test_refspec_only_names_no_branch(self):
        raw = _raw(
            "apps",
            spec={
                "sourceRef": {"kind": "GitRepository", "name": "fleet"},
                "git": {
                    "checkout": {"ref": {"branch": "main"}},
                    "push": {"refspec": "refs/heads/main:refs/heads/auto/main"},
                },
            },
        )
        a = parse_flux_resource(raw, "ImageUpdateAutomation").extra_attributes
        assert a["push_refspec"] == "refs/heads/main:refs/heads/auto/main"
        assert a["push_branch"] == ""
        assert a["summary"] == "apps from GitRepository/fleet"


class TestReceiver:
    def test_full(self):
        raw = _raw(
            "github",
            spec={
                "type": "github",
                "events": ["ping", "push"],
                "interval": "10m",
                "secretRef": {"name": "webhook-token"},
                "resources": [
                    {"kind": "GitRepository", "name": "fleet"},
                    {"kind": "OCIRepository", "name": "app", "namespace": "apps"},
                    {"kind": "Kustomization", "name": "*", "matchLabels": {"team": "a", "app": "x"}},
                    {"kind": "HelmRelease", "name": "*", "namespace": "web", "matchLabels": {"tier": "fe"}},
                ],
            },
            status={"webhookPath": "/hook/abc123", "conditions": [_READY]},
        )
        r = parse_flux_resource(raw, "Receiver", "Automation")
        a = r.extra_attributes
        assert a["receiver_type"] == "github"
        assert a["events"] == ["ping", "push"]
        assert a["resources"] == [
            "GitRepository/fleet",
            "OCIRepository/apps/app",
            "Kustomization/* (app=x,team=a)",
            "HelmRelease/web/* (tier=fe)",
        ]
        assert r.diagnostic_attributes == {"interval": "10m"}
        assert a["summary"] == "github (github)"

    def test_webhook_path_is_not_exposed(self):
        raw = _raw("hook", spec={"type": "generic"}, status={"webhookPath": "/hook/secret"})
        r = parse_flux_resource(raw, "Receiver")
        everything = {**r.extra_attributes, **r.diagnostic_attributes}
        assert "/hook/secret" not in repr(everything)

    def test_empty(self):
        a = parse_flux_resource(_raw("hook"), "Receiver").extra_attributes
        assert a["events"] is None
        assert a["resources"] is None
        assert a["summary"] == "hook"


# ---------------------------------------------------------------------------
# FluxReport (fluxcd.controlplane.io/v1, Flux Operator v0.65.0)
# ---------------------------------------------------------------------------

_COMPONENTS = [
    {"name": "source-controller", "image": "ghcr.io/fluxcd/source-controller:v1.7.0", "ready": True, "status": "Current Deployment is available."},
    {"name": "kustomize-controller", "image": "ghcr.io/fluxcd/kustomize-controller:v1.7.0", "ready": True, "status": "Current Deployment is available."},
]


def _report_spec(**overrides):
    spec = {
        "distribution": {"version": "v2.10.2", "status": "Installed", "managedBy": "flux-operator", "entitlement": "Unknown"},
        "components": [dict(c) for c in _COMPONENTS],
        "reconcilers": [
            {"apiVersion": "kustomize.toolkit.fluxcd.io/v1", "kind": "Kustomization", "stats": {"running": 5, "failing": 0, "suspended": 1}},
            {"apiVersion": "helm.toolkit.fluxcd.io/v2", "kind": "HelmRelease", "stats": {"running": 3, "failing": 0, "suspended": 0}},
        ],
        "sync": {"id": "kustomization/flux-system", "path": "clusters/prod", "ready": True, "source": "https://github.com/org/fleet.git", "status": "Applied revision: main@sha1:abc"},
        "cluster": {"serverVersion": "v1.34.1", "platform": "linux/amd64", "nodes": 3},
        "operator": {"apiVersion": "fluxcd.controlplane.io/v1", "version": "v0.65.0", "platform": "linux/amd64"},
    }
    spec.update(overrides)
    return spec


def _report(spec=None, conditions=None, annotations=None):
    raw = _raw(
        "flux",
        spec=spec if spec is not None else _report_spec(),
        status={"conditions": [{**_READY, "message": "Reporting finished in 120ms"}] if conditions is None else conditions},
        annotations=annotations,
    )
    return parse_flux_resource(raw, "FluxReport", "Controllers")


class TestFluxReportAttributes:
    def test_attributes(self):
        r = _report()
        a = r.extra_attributes
        assert a["distribution_version"] == "v2.10.2"
        assert a["distribution_status"] == "Installed"
        assert a["managed_by"] == "flux-operator"
        assert a["operator_version"] == "v0.65.0"
        assert a["kubernetes_version"] == "v1.34.1"
        assert a["cluster_platform"] == "linux/amd64"
        assert a["cluster_nodes"] == 3
        assert a["components_ready"] == "2/2"
        assert a["components_not_ready"] is None
        assert a["failing_resources"] == 0
        assert a["failing_kinds"] is None
        assert a["suspended_resources"] == 1
        assert a["sync_id"] == "kustomization/flux-system"
        assert a["sync_source"] == "https://github.com/org/fleet.git"
        assert a["sync_path"] == "clusters/prod"
        assert a["sync_ready"] is True
        assert r.diagnostic_attributes == {
            "distribution_version": "v2.10.2",
            "operator_version": "v0.65.0",
            "kubernetes_version": "v1.34.1",
            "failing_resources": 0,
        }
        assert a["summary"] == "Flux v2.10.2: 2/2 components ready"

    def test_no_sync_configured(self):
        r = _report(_report_spec(sync=None))
        assert r.extra_attributes["sync_ready"] is None
        assert r.extra_attributes["sync_id"] == ""
        assert r.ready_status == "ready"


class TestFluxReportState:
    def test_healthy_is_ready_with_the_report_message(self):
        r = _report()
        assert r.ready_status == "ready"
        assert r.reason == "Succeeded"
        assert r.message == "Reporting finished in 120ms"
        assert r.suspend is False

    def test_component_not_ready(self):
        components = [dict(c) for c in _COMPONENTS]
        components[1]["ready"] = False
        r = _report(_report_spec(components=components))
        assert r.ready_status == "not_ready"
        assert r.reason == "ComponentsNotReady"
        assert r.message == "Components not ready: kustomize-controller"
        assert r.extra_attributes["components_ready"] == "1/2"
        assert r.extra_attributes["components_not_ready"] == ["kustomize-controller"]

    def test_sync_not_ready(self):
        sync = dict(_report_spec()["sync"], ready=False, status="kustomize build failed")
        r = _report(_report_spec(sync=sync))
        assert r.ready_status == "not_ready"
        assert r.reason == "SyncNotReady"
        assert r.message == "Sync kustomization/flux-system not ready: kustomize build failed"

    def test_component_and_sync_problems_both_in_message(self):
        components = [dict(c) for c in _COMPONENTS]
        components[0]["ready"] = False
        sync = dict(_report_spec()["sync"], ready=False, status="")
        r = _report(_report_spec(components=components, sync=sync))
        assert r.reason == "ComponentsNotReady"
        assert r.message == (
            "Components not ready: source-controller; "
            "Sync kustomization/flux-system not ready"
        )

    def test_failing_resources_are_degraded(self):
        spec = _report_spec()
        spec["reconcilers"][0]["stats"]["failing"] = 2
        spec["reconcilers"][1]["stats"]["failing"] = 1
        r = _report(spec)
        assert r.ready_status == "degraded"
        assert r.reason == "FailingResources"
        assert r.message == "3 failing resources (Kustomization: 2, HelmRelease: 1)"
        assert r.extra_attributes["failing_kinds"] == ["Kustomization: 2", "HelmRelease: 1"]
        assert r.diagnostic_attributes["failing_resources"] == 3
        assert r.extra_attributes["summary"] == "Flux v2.10.2: 2/2 components ready, 3 failing"

    def test_broken_flux_wins_over_failing_resources(self):
        spec = _report_spec()
        spec["reconcilers"][0]["stats"]["failing"] = 2
        spec["components"][0]["ready"] = False
        assert _report(spec).ready_status == "not_ready"

    def test_not_installed(self):
        spec = _report_spec(
            distribution={"status": "Not Installed", "entitlement": "Unknown"},
            components=[],
            reconcilers=[],
            sync=None,
        )
        r = _report(spec)
        assert r.ready_status == "not_ready"
        assert r.reason == "DistributionNotInstalled"

    def test_distribution_unknown_is_incomplete(self):
        r = _report(_report_spec(distribution={"status": "Unknown"}))
        assert r.ready_status == "unknown"
        assert r.reason == "ReportIncomplete"
        assert "distribution" in r.message

    def test_missing_sections_are_incomplete(self):
        r = _report(_report_spec(components=[], reconcilers=None))
        assert r.ready_status == "unknown"
        assert r.reason == "ReportIncomplete"
        assert r.message == "The Flux Operator could not report: components, reconcilers"

    def test_empty_report_is_incomplete(self):
        r = _report(spec={})
        assert r.ready_status == "unknown"
        assert r.reason == "ReportIncomplete"

    def test_ready_false_uses_the_common_rule(self):
        r = _report(conditions=[{**_READY, "status": "False", "reason": "ReconciliationFailed", "message": "boom"}])
        assert r.ready_status == "not_ready"
        assert r.reason == "ReconciliationFailed"
        assert r.message == "boom"

    def test_ready_unknown_is_unknown(self):
        r = _report(conditions=[{**_READY, "status": "Unknown", "reason": "Progressing"}])
        assert r.ready_status == "unknown"

    def test_no_conditions_yet_is_unknown(self):
        r = _report(conditions=[])
        assert r.ready_status == "unknown"
        assert r.reason == ""

    def test_sync_left_out_counts_as_no_sync(self):
        """The operator writes a partial report without spec.sync when reading
        the sync fails; that cannot be told apart from no sync, so the state
        comes from the rest of the report."""
        spec = _report_spec()
        del spec["sync"]
        spec["reconcilers"][0]["stats"]["failing"] = 1
        r = _report(spec)
        assert r.ready_status == "degraded"
        assert r.extra_attributes["sync_ready"] is None

    def test_disabled_report_is_suspended(self):
        r = _report(annotations={"fluxcd.controlplane.io/reconcile": "disabled"})
        assert r.ready_status == "suspended"
        assert r.suspend is True

    def test_other_reconcile_annotation_is_ignored(self):
        r = _report(annotations={"fluxcd.controlplane.io/reconcile": "enabled"})
        assert r.ready_status == "ready"
        assert r.suspend is False

    def test_bad_stats_values_count_as_zero(self):
        spec = _report_spec()
        spec["reconcilers"][0]["stats"] = {"failing": "x", "suspended": None}
        r = _report(spec)
        assert r.ready_status == "ready"
        assert r.extra_attributes["failing_resources"] == 0


# --- #11: generation not observed, per-kind times ---

def _with_generation(raw: dict, generation) -> dict:
    raw["metadata"]["generation"] = generation
    return raw


class TestGenerationNotObserved:
    """A ready resource whose spec changed since the controller last reported."""

    def _parse(self, generation, observed, ready="True", kind="Kustomization", suspend=False):
        raw = _make_raw_resource(
            kind=kind,
            conditions=[_make_condition(status=ready)],
            status_extra={"observedGeneration": observed} if observed is not None else None,
            spec={"suspend": True} if suspend else None,
        )
        return parse_flux_resource(_with_generation(raw, generation), kind)

    def test_ready_but_behind_is_progressing(self):
        res = self._parse(generation=5, observed=4)
        assert res.ready_status == "progressing"
        assert res.reason == "GenerationNotObserved"
        assert "generation 5" in res.message and "generation 4" in res.message
        assert res.generation == 5

    def test_caught_up_stays_ready(self):
        assert self._parse(generation=5, observed=5).ready_status == "ready"

    def test_failure_stays_not_ready(self):
        """Ready=False is not_ready even with a newer spec (TJ 2026-12-20)."""
        res = self._parse(generation=5, observed=4, ready="False")
        assert res.ready_status == "not_ready"
        assert res.reason == "Succeeded"  # the condition's own reason is kept

    def test_suspended_stays_suspended(self):
        assert self._parse(generation=5, observed=4, suspend=True).ready_status == "suspended"

    def test_missing_fields_change_nothing(self):
        assert self._parse(generation=None, observed=4).ready_status == "ready"
        assert self._parse(generation=5, observed=None).ready_status == "ready"
        assert self._parse(generation="5", observed=4).ready_status == "ready"
        assert self._parse(generation=True, observed=0).ready_status == "ready"

    def test_kind_without_observed_generation(self):
        """FluxInstance has no status.observedGeneration: never affected."""
        assert self._parse(generation=7, observed=None, kind="FluxInstance").ready_status == "ready"


class TestControllerGeneration:
    def _parse(self, generation, observed, ready=1, available=1, desired=1):
        raw = _make_deployment(
            observed_generation=observed, ready_replicas=ready,
            available_replicas=available, desired_replicas=desired,
        )
        raw["metadata"]["generation"] = generation
        return parse_controller_deployment(raw)

    def test_healthy_rollout_not_seen_is_progressing(self):
        res = self._parse(generation=4, observed=3)
        assert res.ready_status == "progressing"
        assert res.reason == "GenerationNotObserved"

    def test_unhealthy_stays_unhealthy(self):
        assert self._parse(generation=4, observed=3, ready=0, available=0).ready_status == "not_ready"
        assert self._parse(generation=4, observed=3, ready=1, available=1, desired=2).ready_status == "degraded"

    def test_caught_up(self):
        assert self._parse(generation=3, observed=3).ready_status == "ready"


class TestTimeAttributes:
    def test_kustomization_last_reconciled(self):
        raw = _make_raw_resource(
            kind="Kustomization",
            conditions=[_make_condition()],
            status_extra={"history": [
                {"digest": "a", "lastReconciled": "2026-12-20T10:00:00Z", "lastReconciledStatus": "ReconciliationSucceeded"},
                {"digest": "b", "lastReconciled": "2026-12-20T12:00:00Z", "lastReconciledStatus": "HealthCheckFailed"},
            ]},
        )
        attrs = parse_flux_resource(raw, "Kustomization").extra_attributes
        assert attrs["last_reconciled"] == "2026-12-20T12:00:00Z"
        assert attrs["last_reconciled_status"] == "HealthCheckFailed"

    def _newest(self, *times):
        raw = _make_raw_resource(
            kind="Kustomization",
            conditions=[_make_condition()],
            status_extra={"history": [
                {"digest": str(i), "lastReconciled": t, "lastReconciledStatus": f"S{i}"}
                for i, t in enumerate(times)
            ]},
        )
        attrs = parse_flux_resource(raw, "Kustomization").extra_attributes
        return attrs["last_reconciled"], attrs["last_reconciled_status"]

    def test_fraction_of_a_second_is_later(self):
        """As text, ...00Z sorts after ...00.5Z; as times it is earlier."""
        assert self._newest("2026-01-01T00:00:00.5Z", "2026-01-01T00:00:00Z") == (
            "2026-01-01T00:00:00.5Z",
            "S0",
        )

    def test_offsets_are_compared_as_instants(self):
        # 11:00+02:00 is 09:00Z, earlier than 10:00Z
        assert self._newest("2026-12-20T11:00:00+02:00", "2026-12-20T10:00:00Z") == (
            "2026-12-20T10:00:00Z",
            "S1",
        )

    def test_nanoseconds_beyond_microseconds(self):
        assert self._newest("2026-01-01T00:00:00.123456999Z", "2026-01-01T00:00:00.123456001Z") == (
            "2026-01-01T00:00:00.123456999Z",
            "S0",
        )

    def test_unparsable_times_are_skipped(self):
        assert self._newest("not a time", "2026-12-20T10:00:00Z", "") == ("2026-12-20T10:00:00Z", "S1")
        assert self._newest("garbage") == ("", "")

    def test_no_history(self):
        attrs = parse_flux_resource(_make_raw_resource(kind="ResourceSet"), "ResourceSet").extra_attributes
        assert attrs["last_reconciled"] == ""

    def test_helm_release_last_deployed(self):
        raw = _make_raw_resource(
            kind="HelmRelease",
            status_extra={"history": [
                {"version": 2, "status": "deployed", "chartVersion": "1.1.0", "lastDeployed": "2026-12-19T08:00:00Z"},
                {"version": 1, "status": "superseded", "chartVersion": "1.0.0", "lastDeployed": "2026-12-01T08:00:00Z"},
            ]},
        )
        assert parse_flux_resource(raw, "HelmRelease").extra_attributes["last_deployed"] == "2026-12-19T08:00:00Z"

    def test_artifact_updated_at(self):
        raw = _make_raw_resource(
            kind="GitRepository",
            status_extra={"artifact": {"revision": "main@sha1:abc", "lastUpdateTime": "2026-12-18T07:00:00Z"}},
        )
        assert parse_flux_resource(raw, "GitRepository").extra_attributes["artifact_updated_at"] == "2026-12-18T07:00:00Z"

    def test_other_kinds_get_no_time_fields(self):
        attrs = parse_flux_resource(_make_raw_resource(kind="Receiver"), "Receiver").extra_attributes
        assert not {"last_reconciled", "last_deployed", "artifact_updated_at"} & set(attrs)
