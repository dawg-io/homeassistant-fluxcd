"""Data models for FluxCD resources."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .const import (
    ANNOTATION_RECONCILE,
    ANNOTATION_RECONCILE_EVERY,
    CATEGORY_CONTROLLERS,
    RECONCILE_DISABLED,
    STATE_DEGRADED,
    STATE_NOT_READY,
    STATE_PROGRESSING,
    STATE_READY,
    STATE_SUSPENDED,
    STATE_UNKNOWN,
)


@dataclass
class FluxCondition:
    """Represents a single Flux status condition."""

    type: str
    status: str
    reason: str
    message: str
    last_transition_time: str


@dataclass
class FluxResource:
    """Base model for a FluxCD resource.

    Contains the common fields extracted from metadata, spec, and status
    of FluxCD custom resources.
    """

    kind: str
    name: str
    namespace: str
    category: str
    ready_status: str  # "ready", "not_ready", "progressing", "suspended", "unknown"
    message: str
    reason: str
    reconcile_time: str
    suspend: bool
    observed_generation: int | None
    conditions: list[FluxCondition] = field(default_factory=list)
    extra_attributes: dict[str, Any] = field(default_factory=dict)
    diagnostic_attributes: dict[str, Any] = field(default_factory=dict)
    # metadata.generation: compared with observed_generation
    generation: int | None = None


def parse_conditions(status: dict[str, Any]) -> list[FluxCondition]:
    """Parse the conditions list from a Flux resource status.

    Flux resources store conditions in status.conditions as a list of
    objects with type, status, reason, message, and lastTransitionTime.
    """
    conditions: list[FluxCondition] = []
    for cond in status.get("conditions", []):
        conditions.append(
            FluxCondition(
                type=cond.get("type", ""),
                status=cond.get("status", ""),
                reason=cond.get("reason", ""),
                message=cond.get("message", ""),
                last_transition_time=cond.get("lastTransitionTime", ""),
            )
        )
    return conditions


def get_ready_condition(
    conditions: list[FluxCondition],
) -> FluxCondition | None:
    """Find the 'Ready' condition from a list of Flux conditions."""
    for cond in conditions:
        if cond.type == "Ready":
            return cond
    return None


def determine_ready_status(conditions: list[FluxCondition]) -> str:
    """Determine the overall ready status from conditions.

    Returns 'ready', 'not_ready', 'progressing', or 'unknown'.

    Flux controllers set Ready to 'Unknown' while a reconciliation is in
    progress, so a Ready condition of 'False' always means a failure.  A
    failing resource that Flux keeps retrying carries Ready=False together
    with Reconciling=True (reason ProgressingWithRetry); it is reported as
    not_ready, not progressing, so the state does not hide the failure or
    flap between retries.
    """
    ready = get_ready_condition(conditions)
    if ready is not None and ready.status == "True":
        return STATE_READY

    if ready is not None and ready.status == "False":
        return STATE_NOT_READY

    # Stalled: the controller gave up until the object changes
    if _get_condition_flag(conditions, "Stalled"):
        return STATE_NOT_READY

    if _get_condition_flag(conditions, "Reconciling"):
        return STATE_PROGRESSING

    return STATE_UNKNOWN


REASON_GENERATION_NOT_OBSERVED = "GenerationNotObserved"

# Kinds whose status.artifact.lastUpdateTime says when the artifact last changed
_ARTIFACT_KINDS = frozenset(
    {"GitRepository", "HelmRepository", "HelmChart", "Bucket", "OCIRepository", "ExternalArtifact"}
)
# Kinds whose status.history[].lastReconciled records each reconciliation
_RECONCILE_HISTORY_KINDS = frozenset({"Kustomization", "FluxInstance", "ResourceSet"})


def _generation_not_observed(generation: Any, observed_generation: Any) -> bool:
    """Return True if the controller has not yet reported on the latest spec.

    Both values must be integers (bool excluded); otherwise nothing is known.
    """
    if not isinstance(generation, int) or isinstance(generation, bool):
        return False
    if not isinstance(observed_generation, int) or isinstance(observed_generation, bool):
        return False
    return observed_generation < generation


def _apply_generation_rule(resource: FluxResource) -> None:
    """Turn an otherwise-ready resource into progressing while its spec is new.

    When metadata.generation is ahead of status.observedGeneration, the
    controller has not finished with the latest spec, so the Ready status it
    reports is about an older one.  Only a ready state is changed: failures
    stay failures (Ready=False is not_ready, TJ 2026-12-20).
    """
    if resource.ready_status != STATE_READY:
        return
    if not _generation_not_observed(resource.generation, resource.observed_generation):
        return
    resource.ready_status = STATE_PROGRESSING
    resource.reason = REASON_GENERATION_NOT_OBSERVED
    resource.message = (
        f"The spec changed (generation {resource.generation}); the controller "
        f"has only reported on generation {resource.observed_generation}"
    )


_FRACTION = re.compile(r"\.(\d+)")


def _parse_time(value: Any) -> tuple[datetime, int] | None:
    """Parse an RFC 3339 time into a sortable (instant, nanoseconds) pair.

    Any offset and any fraction are accepted; the fraction is kept to the
    nanosecond, since datetime keeps only microseconds.  None if it is not
    a time.
    """
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    nanos = 0
    match = _FRACTION.search(text)
    if match:
        digits = match.group(1)
        nanos = int(digits[:9].ljust(9, "0"))
        text = text[: match.start()] + text[match.end():]
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed, nanos


def _latest_reconcile(status: dict[str, Any]) -> tuple[str, str]:
    """Return (lastReconciled, lastReconciledStatus) of the newest history entry.

    Times are compared as instants, not strings: fractions of a second and
    offsets other than Z would sort wrongly as text.
    """
    newest: dict[str, Any] | None = None
    newest_at: tuple[datetime, int] | None = None
    for entry in status.get("history") or []:
        if not isinstance(entry, dict):
            continue
        at = _parse_time(entry.get("lastReconciled"))
        if at is None:
            continue
        if newest_at is None or at > newest_at:
            newest, newest_at = entry, at
    if newest is None:
        return "", ""
    return str(newest["lastReconciled"]), str(newest.get("lastReconciledStatus") or "")


def _time_attributes(kind: str, status: dict[str, Any]) -> dict[str, Any]:
    """Per-kind times Flux records (empty values are dropped by the sensor)."""
    attrs: dict[str, Any] = {}
    if kind in _RECONCILE_HISTORY_KINDS:
        last, last_status = _latest_reconcile(status)
        attrs["last_reconciled"] = last
        attrs["last_reconciled_status"] = last_status
    elif kind == "HelmRelease":
        history = _helm_release_history(status)
        attrs["last_deployed"] = str(history[0].get("lastDeployed") or "") if history else ""
    elif kind in _ARTIFACT_KINDS:
        artifact = status.get("artifact") or {}
        attrs["artifact_updated_at"] = str(artifact.get("lastUpdateTime") or "")
    return attrs


def _get_condition_flag(conditions: list[FluxCondition], cond_type: str) -> bool | None:
    """Return True/False when a named condition exists, or None when absent."""
    for cond in conditions:
        if cond.type == cond_type:
            return cond.status == "True"
    return None


def _format_source_ref(kind: str, name: str, namespace: str = "") -> str:
    """Format a source reference as 'Kind/name' or 'Kind/namespace/name'."""
    if namespace:
        return f"{kind}/{namespace}/{name}"
    return f"{kind}/{name}"


def parse_flux_resource(
    raw: dict[str, Any], kind: str, category: str = ""
) -> FluxResource:
    """Parse a raw Kubernetes custom object into a FluxResource.

    Extracts common fields from metadata, spec, and status, then
    delegates to kind-specific parsers for extra attributes.
    """
    metadata = raw.get("metadata", {})
    spec = raw.get("spec", {})
    status = raw.get("status", {})

    conditions = parse_conditions(status)
    ready_status = determine_ready_status(conditions)
    ready_cond = get_ready_condition(conditions)

    # Suspended resources override the derived ready status
    if spec.get("suspend", False):
        ready_status = STATE_SUSPENDED

    resource = FluxResource(
        kind=kind,
        name=metadata.get("name", ""),
        namespace=metadata.get("namespace", ""),
        category=category,
        ready_status=ready_status,
        message=ready_cond.message if ready_cond else "",
        reason=ready_cond.reason if ready_cond else "",
        reconcile_time=ready_cond.last_transition_time if ready_cond else "",
        suspend=spec.get("suspend", False),
        observed_generation=status.get("observedGeneration"),
        conditions=conditions,
        generation=metadata.get("generation"),
    )

    # A spec the controller has not reported on yet: not ready-for-sure.
    # (Suspended stays suspended; the FluxReport's spec is written by the
    # operator itself and has no observedGeneration.)
    if not resource.suspend and kind != "FluxReport":
        _apply_generation_rule(resource)

    # Parse kind-specific primary and diagnostic attributes
    parser = _KIND_ATTR_PARSERS.get(kind)
    if parser is not None:
        primary, diagnostic = parser(spec, status)
        resource.extra_attributes = primary
        resource.diagnostic_attributes = diagnostic

    # When Flux last did something, per kind (attributes only)
    resource.extra_attributes.update(_time_attributes(kind, status))

    # Flux Operator kinds carry their interval in an annotation, not the spec
    if kind == "ResourceSet":
        annotations = metadata.get("annotations") or {}
        resource.diagnostic_attributes["interval"] = annotations.get(
            ANNOTATION_RECONCILE_EVERY
        )

    # A FluxReport's Ready condition only says the report was written, so its
    # state comes from what the report says about Flux.
    if kind == "FluxReport":
        _apply_flux_report_state(resource, metadata, spec)

    # Compute and store a human-readable summary
    summary = _compute_summary(resource)
    if summary:
        resource.extra_attributes["summary"] = summary

    return resource


def _compute_summary(resource: FluxResource) -> str:
    """Compute a short human-readable summary for the resource."""
    attrs = resource.extra_attributes
    kind = resource.kind
    name = resource.name

    if kind == "HelmChart":
        chart = attrs.get("chart", name)
        version = attrs.get("version", "")
        source = attrs.get("source", "")
        parts = [p for p in [chart, version] if p]
        base = " ".join(parts)
        return f"{base} from {source}" if source else base

    if kind == "HelmRelease":
        chart = attrs.get("chart_name", name)
        version = attrs.get("chart_version", "")
        source = attrs.get("source", "")
        parts = [p for p in [chart, version] if p]
        base = " ".join(parts)
        return f"{base} from {source}" if source else base

    if kind in ("GitRepository", "OCIRepository", "HelmRepository"):
        url = attrs.get("url", "")
        ref = (
            attrs.get("branch")
            or attrs.get("tag")
            or attrs.get("semver")
            or attrs.get("commit")
            or ""
        )
        base = f"{name} {ref}".strip() if ref else name
        return f"{base} from {url}" if url else base

    if kind == "Bucket":
        bucket = attrs.get("bucket_name", name)
        endpoint = attrs.get("endpoint", "")
        return f"{bucket} from {endpoint}" if endpoint else bucket

    if kind == "Kustomization":
        path = attrs.get("path", "")
        source = attrs.get("source", "")
        base = f"{name}{' ' + path if path else ''}"
        return f"{base} from {source}" if source else base

    if kind == "FluxInstance":
        version = attrs.get("distribution_version", "")
        return f"FluxCD {version}".strip() if version else "FluxCD"

    if kind in ("ResourceSet", "ExternalArtifact"):
        source = attrs.get("source", "")
        return f"{name} from {source}" if source else name

    if kind == "ResourceSetInputProvider":
        provider_type = attrs.get("provider_type", "")
        url = attrs.get("url", "")
        base = f"{name} ({provider_type})" if provider_type else name
        return f"{base} from {url}" if url else base

    if kind == "ArtifactGenerator":
        return name

    if kind == "ImageRepository":
        image = attrs.get("image", "")
        tag_count = resource.diagnostic_attributes.get("tag_count")
        base = f"{name}: {tag_count} tags" if tag_count is not None else name
        return f"{base} from {image}" if image else base

    if kind == "ImagePolicy":
        tag = attrs.get("latest_tag", "")
        return f"{name} \u2192 {tag}" if tag else name

    if kind == "ImageUpdateAutomation":
        branch = attrs.get("push_branch", "")
        if not branch and not attrs.get("push_refspec"):
            branch = attrs.get("checkout_branch", "")
        source = attrs.get("source", "")
        base = f"{name} pushes to {branch}" if branch else name
        return f"{base} from {source}" if source else base

    if kind == "Receiver":
        receiver_type = attrs.get("receiver_type", "")
        return f"{name} ({receiver_type})" if receiver_type else name

    if kind == "FluxReport":
        version = attrs.get("distribution_version", "")
        base = f"Flux {version}" if version else "Flux"
        details = []
        if attrs.get("components_ready"):
            details.append(f"{attrs['components_ready']} components ready")
        failing = attrs.get("failing_resources") or 0
        if failing:
            details.append(f"{failing} failing")
        return f"{base}: {', '.join(details)}" if details else base

    return ""


# ---------------------------------------------------------------------------
# Kind-specific attribute parsers
# Each returns (primary_attrs, diagnostic_attrs).
# ---------------------------------------------------------------------------


def _parse_git_repository_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract GitRepository-specific attributes from spec and status."""
    artifact = status.get("artifact", {})
    ref = spec.get("ref", {})
    primary: dict[str, Any] = {
        "url": spec.get("url", ""),
        "branch": ref.get("branch", ""),
        "tag": ref.get("tag", ""),
        "semver": ref.get("semver", ""),
        "commit": ref.get("commit", ""),
    }
    diagnostic: dict[str, Any] = {
        "artifact_revision": artifact.get("revision", ""),
        "artifact_checksum": artifact.get("digest", ""),
        "interval": spec.get("interval", ""),
    }
    return primary, diagnostic


def _parse_kustomization_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract Kustomization-specific attributes from spec and status."""
    source_ref = spec.get("sourceRef", {})
    source_kind = source_ref.get("kind", "")
    source_name = source_ref.get("name", "")
    source_namespace = source_ref.get("namespace", "")
    primary: dict[str, Any] = {
        "path": spec.get("path", ""),
        "prune": spec.get("prune", False),
        "source": _format_source_ref(source_kind, source_name, source_namespace)
        if source_kind
        else "",
        # Normalized ref fields for entity relationship resolution
        "source_ref_kind": source_kind,
        "source_ref_name": source_name,
        "source_ref_namespace": source_namespace,
    }
    diagnostic: dict[str, Any] = {
        "interval": spec.get("interval", ""),
        "last_applied_revision": status.get("lastAppliedRevision", ""),
        "last_attempted_revision": status.get("lastAttemptedRevision", ""),
    }
    return primary, diagnostic


def _helm_release_history(status: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the HelmRelease status.history snapshots, newest release first.

    Each snapshot describes one Helm release revision (version, status,
    chartName, chartVersion, appVersion, ...).  helm-controller keeps the
    list up to the last successful release.
    """

    def _version(snapshot: dict[str, Any]) -> int:
        try:
            return int(snapshot.get("version") or 0)
        except (TypeError, ValueError):
            return 0

    history = [h for h in status.get("history") or [] if isinstance(h, dict)]
    return sorted(history, key=_version, reverse=True)


def _parse_helm_release_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract HelmRelease-specific attributes from spec and status.

    HelmRelease supports two chart-referencing styles:
    - spec.chart.spec.sourceRef  — inline chart spec with a source reference
      (HelmRepository, GitRepository or Bucket)
    - spec.chartRef              — direct reference to an OCIRepository,
      HelmChart or ExternalArtifact

    We parse both and expose separate source_ref_* and chart_ref_* fields so
    that the sensor layer can resolve either to a linked HA entity/device.

    A chartRef release has no chart name or version in its spec, so those
    fall back to status.history, which also replaces the removed
    status.lastAppliedRevision and the deprecated status.lastReleaseRevision.
    """
    chart_spec = (spec.get("chart") or {}).get("spec") or {}
    source_ref = chart_spec.get("sourceRef") or {}
    source_kind = source_ref.get("kind", "")
    source_name = source_ref.get("name", "")
    source_namespace = source_ref.get("namespace", "")

    chart_ref = spec.get("chartRef") or {}
    chart_ref_kind = chart_ref.get("kind", "")
    chart_ref_name = chart_ref.get("name", "")
    chart_ref_namespace = chart_ref.get("namespace", "")

    history = _helm_release_history(status)
    latest = history[0] if history else {}
    # The release Helm currently has installed.  There is none after a failed
    # first install or an uninstall; a failed upgrade leaves the previous
    # release deployed.
    deployed = next((h for h in history if h.get("status") == "deployed"), {})

    primary: dict[str, Any] = {
        "chart_name": chart_spec.get("chart") or latest.get("chartName", ""),
        "chart_version": chart_spec.get("version") or deployed.get("chartVersion", ""),
        "source": _format_source_ref(source_kind, source_name, source_namespace) if source_kind else "",
        # Normalized ref fields for entity relationship resolution
        "source_ref_kind": source_kind,
        "source_ref_name": source_name,
        "source_ref_namespace": source_namespace,
        # Direct chart reference (spec.chartRef)
        "chart_ref_kind": chart_ref_kind,
        "chart_ref_name": chart_ref_name,
        "chart_ref_namespace": chart_ref_namespace,
    }
    diagnostic: dict[str, Any] = {
        "interval": spec.get("interval", ""),
        # Chart version of the currently deployed release.  Objects served by
        # a pre-v2 API have no history and still carry lastAppliedRevision.
        "last_applied_revision": deployed.get("chartVersion", "")
        if history
        else status.get("lastAppliedRevision", ""),
        "last_attempted_revision": status.get("lastAttemptedRevision", ""),
        "last_release_revision": latest.get("version")
        if latest
        else status.get("lastReleaseRevision"),
    }
    return primary, diagnostic


def _parse_helm_repository_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract HelmRepository-specific attributes from spec and status."""
    artifact = status.get("artifact", {})
    primary: dict[str, Any] = {
        "url": spec.get("url", ""),
        "repo_type": spec.get("type", "default"),
    }
    diagnostic: dict[str, Any] = {
        "interval": spec.get("interval", ""),
        "artifact_revision": artifact.get("revision", ""),
        "artifact_checksum": artifact.get("digest", ""),
    }
    return primary, diagnostic


def _parse_helm_chart_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract HelmChart-specific attributes from spec and status."""
    artifact = status.get("artifact", {})
    source_ref = spec.get("sourceRef", {})
    source_kind = source_ref.get("kind", "")
    source_name = source_ref.get("name", "")
    source_namespace = source_ref.get("namespace", "")
    primary: dict[str, Any] = {
        "chart": spec.get("chart", ""),
        "version": spec.get("version", ""),
        "source": _format_source_ref(source_kind, source_name, source_namespace)
        if source_kind
        else "",
        # Normalized ref fields for entity relationship resolution
        "source_ref_kind": source_kind,
        "source_ref_name": source_name,
        "source_ref_namespace": source_namespace,
    }
    diagnostic: dict[str, Any] = {
        "interval": spec.get("interval", ""),
        "artifact_revision": artifact.get("revision", ""),
        "artifact_checksum": artifact.get("digest", ""),
    }
    return primary, diagnostic


def _parse_bucket_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract Bucket-specific attributes from spec and status."""
    artifact = status.get("artifact", {})
    primary: dict[str, Any] = {
        "bucket_name": spec.get("bucketName", ""),
        "endpoint": spec.get("endpoint", ""),
        "provider": spec.get("provider", "generic"),
        "region": spec.get("region", ""),
        "prefix": spec.get("prefix", ""),
    }
    diagnostic: dict[str, Any] = {
        "interval": spec.get("interval", ""),
        "artifact_revision": artifact.get("revision", ""),
        "artifact_checksum": artifact.get("digest", ""),
    }
    return primary, diagnostic


def _parse_oci_repository_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract OCIRepository-specific attributes from spec and status."""
    artifact = status.get("artifact", {})
    ref = spec.get("ref", {})
    primary: dict[str, Any] = {
        "url": spec.get("url", ""),
        "tag": ref.get("tag", ""),
        "semver": ref.get("semver", ""),
        "digest": ref.get("digest", ""),
    }
    diagnostic: dict[str, Any] = {
        "interval": spec.get("interval", ""),
        "artifact_revision": artifact.get("revision", ""),
        "artifact_checksum": artifact.get("digest", ""),
    }
    return primary, diagnostic


def _parse_flux_instance_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract FluxInstance-specific attributes from spec and status."""
    distribution = spec.get("distribution", {})
    primary: dict[str, Any] = {
        "distribution_version": distribution.get("version", ""),
        "distribution_registry": distribution.get("registry", ""),
        "cluster_domain": spec.get("cluster", {}).get("domain", ""),
    }
    diagnostic: dict[str, Any] = {
        "last_applied_revision": status.get("lastAppliedRevision", ""),
        "last_attempted_revision": status.get("lastAttemptedRevision", ""),
    }
    return primary, diagnostic


def _parse_resource_set_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract ResourceSet-specific attributes from spec and status.

    spec.inputsFrom is a list of ResourceSetInputProvider references in the
    ResourceSet's own namespace.  Each entry names a provider or selects
    providers by label.  The first named provider is exposed through the
    normalized source_ref_* fields so it can be linked to its HA entity.
    """
    providers: list[str] = []
    first_kind = ""
    first_name = ""
    for ref in spec.get("inputsFrom") or []:
        if not isinstance(ref, dict):
            continue
        ref_kind = ref.get("kind") or "ResourceSetInputProvider"
        ref_name = ref.get("name", "")
        if ref_name:
            providers.append(_format_source_ref(ref_kind, ref_name))
            if not first_name:
                first_kind, first_name = ref_kind, ref_name
        elif ref.get("selector") is not None:
            providers.append(f"{ref_kind} (selector)")

    primary: dict[str, Any] = {
        "source": _format_source_ref(first_kind, first_name) if first_name else "",
        "input_providers": providers or None,
        # Normalized ref fields for entity relationship resolution
        "source_ref_kind": first_kind,
        "source_ref_name": first_name,
        "source_ref_namespace": "",
    }
    # The interval comes from an annotation; parse_flux_resource fills it in.
    diagnostic: dict[str, Any] = {}
    return primary, diagnostic


def _parse_artifact_generator_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract ArtifactGenerator-specific attributes from spec and status.

    An ArtifactGenerator combines or splits sources (spec.sources) into
    ExternalArtifacts (spec.artifacts).  status.inventory lists what it
    manages: the generated ExternalArtifacts and any managed Namespaces.
    """
    sources = [
        _format_source_ref(
            src.get("kind", ""), src.get("name", ""), src.get("namespace", "")
        )
        for src in spec.get("sources") or []
        if isinstance(src, dict) and src.get("kind") and src.get("name")
    ]
    artifacts = [
        art["name"]
        for art in spec.get("artifacts") or []
        if isinstance(art, dict) and art.get("name")
    ]
    primary: dict[str, Any] = {
        "sources": sources or None,
        "artifacts": artifacts or None,
    }
    diagnostic: dict[str, Any] = {
        "artifact_count": sum(
            1
            for item in status.get("inventory") or []
            if isinstance(item, dict)
            and item.get("kind", "ExternalArtifact") == "ExternalArtifact"
        ),
    }
    return primary, diagnostic


def _parse_external_artifact_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract ExternalArtifact-specific attributes from spec and status.

    The only spec field is the optional sourceRef, which points at the
    object that produces the artifact (for example an ArtifactGenerator).
    """
    artifact = status.get("artifact") or {}
    source_ref = spec.get("sourceRef") or {}
    source_kind = source_ref.get("kind", "")
    source_name = source_ref.get("name", "")
    source_namespace = source_ref.get("namespace", "")
    primary: dict[str, Any] = {
        "source": _format_source_ref(source_kind, source_name, source_namespace)
        if source_kind
        else "",
        # Normalized ref fields for entity relationship resolution
        "source_ref_kind": source_kind,
        "source_ref_name": source_name,
        "source_ref_namespace": source_namespace,
    }
    diagnostic: dict[str, Any] = {
        "artifact_revision": artifact.get("revision", ""),
        "artifact_checksum": artifact.get("digest", ""),
    }
    return primary, diagnostic


def _parse_resource_set_input_provider_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract ResourceSetInputProvider-specific attributes from spec and status."""
    exported = status.get("exportedInputs")
    primary: dict[str, Any] = {
        "provider_type": spec.get("type", ""),
        "url": spec.get("url", ""),
        "exported_inputs": len(exported) if isinstance(exported, list) else None,
    }
    diagnostic: dict[str, Any] = {}
    return primary, diagnostic


def _parse_image_repository_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract ImageRepository-specific attributes from spec and status."""
    scan = status.get("lastScanResult") or {}
    latest_tags = scan.get("latestTags")
    primary: dict[str, Any] = {
        "image": spec.get("image", ""),
        "canonical_image_name": status.get("canonicalImageName", ""),
        "provider": spec.get("provider") or "generic",
        "latest_tags": list(latest_tags)
        if isinstance(latest_tags, list) and latest_tags
        else None,
    }
    diagnostic: dict[str, Any] = {
        "interval": spec.get("interval", ""),
        "tag_count": scan.get("tagCount"),
        "last_scan_time": scan.get("scanTime", ""),
    }
    return primary, diagnostic


def _format_image_ref(ref: dict[str, Any]) -> str:
    """Format an ImagePolicy image reference as name:tag[@digest]."""
    name = ref.get("name", "")
    tag = ref.get("tag", "")
    digest = ref.get("digest", "")
    if not name:
        return ""
    image = f"{name}:{tag}" if tag else name
    return f"{image}@{digest}" if digest else image


def _format_image_policy_rule(policy: dict[str, Any]) -> str:
    """Describe an ImagePolicy's spec.policy as 'semver <range>' and so on."""
    semver = policy.get("semver")
    if isinstance(semver, dict):
        return f"semver {semver.get('range', '')}".strip()
    for rule in ("numerical", "alphabetical"):
        value = policy.get(rule)
        if isinstance(value, dict):
            # Flux defaults the order to ascending
            return f"{rule} {value.get('order') or 'asc'}"
    return ""


def _parse_image_policy_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract ImagePolicy-specific attributes from spec and status.

    spec.imageRepositoryRef is exposed through the normalized source_ref_*
    fields so the policy links to its ImageRepository entity.
    """
    latest = status.get("latestRef") or {}
    previous = status.get("observedPreviousRef") or {}
    repo_ref = spec.get("imageRepositoryRef") or {}
    repo_name = repo_ref.get("name", "")
    repo_namespace = repo_ref.get("namespace", "")
    primary: dict[str, Any] = {
        "latest_image": _format_image_ref(latest),
        "latest_tag": latest.get("tag", ""),
        "previous_tag": previous.get("tag", ""),
        "policy": _format_image_policy_rule(spec.get("policy") or {}),
        "image_repository": _format_source_ref(
            "ImageRepository", repo_name, repo_namespace
        )
        if repo_name
        else "",
        # Normalized ref fields for entity relationship resolution
        "source_ref_kind": "ImageRepository" if repo_name else "",
        "source_ref_name": repo_name,
        "source_ref_namespace": repo_namespace,
    }
    diagnostic: dict[str, Any] = {
        "latest_tag": latest.get("tag", ""),
    }
    return primary, diagnostic


def _parse_image_update_automation_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract ImageUpdateAutomation-specific attributes from spec and status.

    Branches are reported only as the automation's own spec sets them: an
    empty checkout branch means it uses the GitRepository's reference, and a
    push refspec may push somewhere other than a branch.
    """
    source_ref = spec.get("sourceRef") or {}
    source_name = source_ref.get("name", "")
    # Flux defaults the kind to GitRepository
    source_kind = source_ref.get("kind") or ("GitRepository" if source_name else "")
    source_namespace = source_ref.get("namespace", "")
    git = spec.get("git") or {}
    checkout_ref = (git.get("checkout") or {}).get("ref") or {}
    push = git.get("push") or {}
    primary: dict[str, Any] = {
        "source": _format_source_ref(source_kind, source_name, source_namespace)
        if source_name
        else "",
        # Normalized ref fields for entity relationship resolution
        "source_ref_kind": source_kind,
        "source_ref_name": source_name,
        "source_ref_namespace": source_namespace,
        "checkout_branch": checkout_ref.get("branch", ""),
        "push_branch": push.get("branch", ""),
        "push_refspec": push.get("refspec", ""),
        "update_path": (spec.get("update") or {}).get("path", ""),
    }
    diagnostic: dict[str, Any] = {
        "interval": spec.get("interval", ""),
        "last_automation_run_time": status.get("lastAutomationRunTime", ""),
        "last_push_commit": status.get("lastPushCommit", ""),
        "last_push_time": status.get("lastPushTime", ""),
    }
    return primary, diagnostic


def _format_receiver_resource(ref: dict[str, Any]) -> str:
    """Format a Receiver spec.resources entry.

    A named resource is 'Kind/name' or 'Kind/namespace/name'; a wildcard
    ('*') with matchLabels becomes 'Kind/namespace/* (key=value,...)'.
    """
    kind = ref.get("kind", "")
    name = ref.get("name", "")
    namespace = ref.get("namespace", "")
    base = _format_source_ref(kind, name, namespace)
    labels = ref.get("matchLabels")
    if name == "*" and isinstance(labels, dict) and labels:
        selector = ",".join(f"{k}={v}" for k, v in sorted(labels.items()))
        return f"{base} ({selector})"
    return base


def _parse_receiver_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract Receiver-specific attributes from spec and status.

    status.webhookPath is left out on purpose: it is derived from the
    Receiver's secret token, and anyone who knows it can call the webhook.
    """
    events = spec.get("events")
    resources = [
        _format_receiver_resource(ref)
        for ref in spec.get("resources") or []
        if isinstance(ref, dict) and ref.get("kind") and ref.get("name")
    ]
    primary: dict[str, Any] = {
        "receiver_type": spec.get("type", ""),
        "events": list(events) if isinstance(events, list) and events else None,
        "resources": resources or None,
    }
    diagnostic: dict[str, Any] = {
        "interval": spec.get("interval", ""),
    }
    return primary, diagnostic


def _as_int(value: Any) -> int:
    """Return value as an int, or 0 when it is not a number."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _parse_flux_report_attrs(
    spec: dict[str, Any], status: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract FluxReport attributes.

    The Flux Operator writes the report into spec: distribution, components,
    reconcilers, sync, cluster and operator.  status has only conditions.
    """
    distribution = spec.get("distribution") or {}
    cluster = spec.get("cluster") or {}
    operator = spec.get("operator") or {}
    sync = spec.get("sync") or {}

    components = [c for c in spec.get("components") or [] if isinstance(c, dict)]
    not_ready = [c.get("name", "") for c in components if not c.get("ready")]

    failing_total = 0
    suspended_total = 0
    failing_kinds: list[str] = []
    for rec in spec.get("reconcilers") or []:
        if not isinstance(rec, dict):
            continue
        stats = rec.get("stats") or {}
        failing = _as_int(stats.get("failing"))
        failing_total += failing
        suspended_total += _as_int(stats.get("suspended"))
        if failing:
            failing_kinds.append(f"{rec.get('kind', '')}: {failing}")

    primary: dict[str, Any] = {
        "distribution_version": distribution.get("version", ""),
        "distribution_status": distribution.get("status", ""),
        "managed_by": distribution.get("managedBy", ""),
        "operator_version": operator.get("version", ""),
        "kubernetes_version": cluster.get("serverVersion", ""),
        "cluster_platform": cluster.get("platform", ""),
        "cluster_nodes": cluster.get("nodes"),
        "components_ready": f"{len(components) - len(not_ready)}/{len(components)}"
        if components
        else "",
        "components_not_ready": not_ready or None,
        "failing_resources": failing_total,
        "failing_kinds": failing_kinds or None,
        "suspended_resources": suspended_total,
        "sync_id": sync.get("id", ""),
        "sync_source": sync.get("source", ""),
        "sync_path": sync.get("path", ""),
        "sync_ready": sync.get("ready") if sync else None,
        "sync_status": sync.get("status", ""),
    }
    diagnostic: dict[str, Any] = {
        "distribution_version": distribution.get("version", ""),
        "operator_version": operator.get("version", ""),
        "kubernetes_version": cluster.get("serverVersion", ""),
        "failing_resources": failing_total,
    }
    return primary, diagnostic


def _apply_flux_report_state(
    resource: FluxResource, metadata: dict[str, Any], spec: dict[str, Any]
) -> None:
    """Set a FluxReport's state from the report's contents.

    The operator marks the report Ready after every run, even when the report
    says Flux is broken or it could not read part of the cluster, so Ready
    alone says nothing about Flux's health.  Order:

    1. reconcile annotation "disabled" -> suspended (the report is frozen)
    2. Ready not True -> the common rule (not_ready / progressing / unknown)
    3. Flux not installed -> not_ready
    4. report incomplete (distribution status unknown, no components or no
       reconcilers) -> unknown
    5. a component not ready, or the cluster sync not ready -> not_ready
       (the operator leaves spec.sync out both when no sync is set up and
       when reading it failed, so a missing sync is not counted)
    6. resources failing -> degraded
    7. otherwise -> ready
    """
    annotations = metadata.get("annotations") or {}
    if annotations.get(ANNOTATION_RECONCILE) == RECONCILE_DISABLED:
        resource.suspend = True
        resource.ready_status = STATE_SUSPENDED
        return

    if resource.ready_status != STATE_READY:
        return

    attrs = resource.extra_attributes
    distribution = spec.get("distribution") or {}
    dist_status = distribution.get("status", "")

    def _set(state: str, reason: str, message: str) -> None:
        resource.ready_status = state
        resource.reason = reason
        resource.message = message

    if dist_status == "Not Installed":
        _set(STATE_NOT_READY, "DistributionNotInstalled", "Flux is not installed")
        return

    missing = []
    if not dist_status or dist_status == "Unknown":
        missing.append("distribution")
    if not attrs.get("components_ready"):
        missing.append("components")
    if not any(isinstance(r, dict) for r in spec.get("reconcilers") or []):
        missing.append("reconcilers")
    if missing:
        _set(
            STATE_UNKNOWN,
            "ReportIncomplete",
            "The Flux Operator could not report: " + ", ".join(missing),
        )
        return

    problems: list[str] = []
    reasons: list[str] = []
    if attrs.get("components_not_ready"):
        reasons.append("ComponentsNotReady")
        problems.append(
            "Components not ready: " + ", ".join(attrs["components_not_ready"])
        )
    sync = spec.get("sync") or {}
    if sync and not sync.get("ready"):
        reasons.append("SyncNotReady")
        detail = (sync.get("status") or "").strip()
        sync_id = sync.get("id", "")
        problems.append(
            f"Sync {sync_id} not ready" + (f": {detail}" if detail else "")
        )
    if problems:
        _set(STATE_NOT_READY, reasons[0], "; ".join(problems))
        return

    failing = attrs.get("failing_resources") or 0
    if failing:
        kinds = ", ".join(attrs.get("failing_kinds") or [])
        _set(
            STATE_DEGRADED,
            "FailingResources",
            f"{failing} failing resources" + (f" ({kinds})" if kinds else ""),
        )


# Map resource kind to its attribute parser
_KIND_ATTR_PARSERS: dict[
    str,
    Callable[
        [dict[str, Any], dict[str, Any]],
        tuple[dict[str, Any], dict[str, Any]],
    ],
] = {
    "GitRepository": _parse_git_repository_attrs,
    "Kustomization": _parse_kustomization_attrs,
    "HelmRelease": _parse_helm_release_attrs,
    "HelmRepository": _parse_helm_repository_attrs,
    "HelmChart": _parse_helm_chart_attrs,
    "Bucket": _parse_bucket_attrs,
    "OCIRepository": _parse_oci_repository_attrs,
    "FluxInstance": _parse_flux_instance_attrs,
    "ResourceSet": _parse_resource_set_attrs,
    "ArtifactGenerator": _parse_artifact_generator_attrs,
    "ExternalArtifact": _parse_external_artifact_attrs,
    "ResourceSetInputProvider": _parse_resource_set_input_provider_attrs,
    "ImageRepository": _parse_image_repository_attrs,
    "ImagePolicy": _parse_image_policy_attrs,
    "ImageUpdateAutomation": _parse_image_update_automation_attrs,
    "Receiver": _parse_receiver_attrs,
    "FluxReport": _parse_flux_report_attrs,
}


# ---------------------------------------------------------------------------
# FluxCD controller component parsing
# ---------------------------------------------------------------------------


def _determine_controller_status(
    desired: int,
    ready: int,
    available: int,
    conditions: list[dict[str, Any]],
) -> str:
    """Derive a controller ready status from Deployment replica counts and conditions.

    Status mapping:
    - progressing: a Progressing condition is active (rolling update in progress)
    - ready: all desired replicas are available and ready
    - degraded: some (but not all) replicas are available
    - not_ready: no replicas are available
    - unknown: replica counts are unavailable
    """
    # Check for an active Progressing condition first
    for cond in conditions:
        if cond.get("type") == "Progressing" and cond.get("status") == "True":
            reason = cond.get("reason", "")
            # "NewReplicaSetAvailable" means the rollout finished — not progressing
            if reason != "NewReplicaSetAvailable":
                return STATE_PROGRESSING

    if desired <= 0:
        return STATE_UNKNOWN

    if available >= desired and ready >= desired:
        return STATE_READY

    if available > 0:
        return STATE_DEGRADED

    return STATE_NOT_READY


def parse_controller_deployment(raw: dict[str, Any]) -> FluxResource:
    """Parse a raw Kubernetes Deployment object into a FluxResource.

    Converts the Deployment's replica counts and conditions into the standard
    FluxResource model so that controller components can be handled by the
    same sensor infrastructure as CRD resources.
    """
    metadata = raw.get("metadata", {})
    spec = raw.get("spec", {})
    status = raw.get("status", {})

    name = metadata.get("name", "")
    namespace = metadata.get("namespace", "")

    desired_raw = spec.get("replicas")
    desired: int = desired_raw if desired_raw is not None else 1
    ready_replicas: int = status.get("readyReplicas") or 0
    available_replicas: int = status.get("availableReplicas") or 0
    observed_generation: int | None = status.get("observedGeneration")
    generation: int | None = metadata.get("generation")

    raw_conditions: list[dict[str, Any]] = status.get("conditions", [])

    ready_status = _determine_controller_status(
        desired, ready_replicas, available_replicas, raw_conditions
    )

    # Convert Deployment conditions to FluxConditions for a consistent interface
    flux_conditions: list[FluxCondition] = []
    last_transition_time = ""
    message = ""
    reason = ""
    for cond in raw_conditions:
        flux_conditions.append(
            FluxCondition(
                type=cond.get("type", ""),
                status=cond.get("status", ""),
                reason=cond.get("reason", ""),
                message=cond.get("message", ""),
                last_transition_time=cond.get("lastTransitionTime", ""),
            )
        )
        # Use the Available condition as the primary message/reason source
        if cond.get("type") == "Available":
            message = cond.get("message", "")
            reason = cond.get("reason", "")
            last_transition_time = cond.get("lastTransitionTime", "")

    # Extract image version tag from the first container image (e.g. v2.3.0)
    containers: list[dict[str, Any]] = (
        spec.get("template", {}).get("spec", {}).get("containers", [])
    )
    image_tag = ""
    if containers:
        image: str = containers[0].get("image", "")
        if ":" in image:
            image_tag = image.rsplit(":", 1)[-1]

    extra_attributes: dict[str, Any] = {
        "desired_replicas": desired,
        "ready_replicas": ready_replicas,
        "available_replicas": available_replicas,
    }
    if image_tag:
        extra_attributes["version"] = image_tag

    resource = FluxResource(
        kind="ControllerComponent",
        name=name,
        namespace=namespace,
        category=CATEGORY_CONTROLLERS,
        ready_status=ready_status,
        message=message,
        reason=reason,
        reconcile_time=last_transition_time,
        suspend=False,
        observed_generation=observed_generation,
        conditions=flux_conditions,
        extra_attributes=extra_attributes,
        diagnostic_attributes={},
        generation=generation,
    )
    # A rollout the Deployment controller has not picked up yet
    _apply_generation_rule(resource)
    return resource
