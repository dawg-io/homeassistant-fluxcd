"""Constants for the FluxCD integration."""

from __future__ import annotations

# Domain name for this integration
DOMAIN = "fluxcd_k8s"

# Configuration keys
CONF_ACCESS_MODE = "access_mode"
CONF_KUBECONFIG_PATH = "kubeconfig_path"
CONF_NAMESPACE = "namespace"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_LABEL_SELECTOR = "label_selector"
CONF_CONTROLLER_NAMESPACE = "controller_namespace"

# Access modes
ACCESS_MODE_IN_CLUSTER = "in_cluster"
ACCESS_MODE_KUBECONFIG = "kubeconfig"

# Default values
DEFAULT_NAME = "FluxCD"
DEFAULT_SCAN_INTERVAL = 60  # seconds
DEFAULT_NAMESPACE = ""  # empty means all namespaces
DEFAULT_LABEL_SELECTOR = ""
# Where the Flux controllers (and the Flux Operator with its FluxReport) run
DEFAULT_CONTROLLER_NAMESPACE = "flux-system"

# Categories
CATEGORY_SOURCES = "Sources"
CATEGORY_DEPLOYMENTS = "Deployments"
CATEGORY_CONTROLLERS = "Controllers"
CATEGORY_AUTOMATION = "Automation"

# ---------------------------------------------------------------------------
# FluxCD CRD definitions
# Each entry: group, version, plural, kind, category, resource_type
#
# "version" is the version served by current Flux releases (checked against
# the Flux v2.10 and Flux Operator v0.65 CRDs).  When the cluster answers 404
# for it, the API client asks the cluster which version it does serve, so
# older and newer Flux releases keep working without a change here.
# ---------------------------------------------------------------------------

# Sources (source.toolkit.fluxcd.io)
FLUX_GITREPOSITORY = {
    "group": "source.toolkit.fluxcd.io",
    "version": "v1",
    "plural": "gitrepositories",
    "kind": "GitRepository",
    "category": CATEGORY_SOURCES,
    "resource_type": "Git Repositories",
}

FLUX_HELMREPOSITORY = {
    "group": "source.toolkit.fluxcd.io",
    "version": "v1",
    "plural": "helmrepositories",
    "kind": "HelmRepository",
    "category": CATEGORY_SOURCES,
    "resource_type": "Helm Repositories",
}

FLUX_HELMCHART = {
    "group": "source.toolkit.fluxcd.io",
    "version": "v1",
    "plural": "helmcharts",
    "kind": "HelmChart",
    "category": CATEGORY_SOURCES,
    "resource_type": "Helm Charts",
}

FLUX_BUCKET = {
    "group": "source.toolkit.fluxcd.io",
    "version": "v1",
    "plural": "buckets",
    "kind": "Bucket",
    "category": CATEGORY_SOURCES,
    "resource_type": "Buckets",
}

FLUX_OCIREPOSITORY = {
    "group": "source.toolkit.fluxcd.io",
    "version": "v1",
    "plural": "ocirepositories",
    "kind": "OCIRepository",
    "category": CATEGORY_SOURCES,
    "resource_type": "OCI Repositories",
}

# ArtifactGenerator is reconciled by source-watcher and lives in its own group.
FLUX_ARTIFACTGENERATOR = {
    "group": "source.extensions.fluxcd.io",
    "version": "v1beta1",
    "plural": "artifactgenerators",
    "kind": "ArtifactGenerator",
    "category": CATEGORY_SOURCES,
    "resource_type": "Artifact Generators",
}

FLUX_EXTERNALARTIFACT = {
    "group": "source.toolkit.fluxcd.io",
    "version": "v1",
    "plural": "externalartifacts",
    "kind": "ExternalArtifact",
    "category": CATEGORY_SOURCES,
    "resource_type": "External Artifacts",
}

FLUX_RESOURCESETINPUTPROVIDER = {
    "group": "fluxcd.controlplane.io",
    "version": "v1",
    "plural": "resourcesetinputproviders",
    "kind": "ResourceSetInputProvider",
    "category": CATEGORY_SOURCES,
    "resource_type": "Resource Set Input Providers",
}

# Deployments
FLUX_KUSTOMIZATION = {
    "group": "kustomize.toolkit.fluxcd.io",
    "version": "v1",
    "plural": "kustomizations",
    "kind": "Kustomization",
    "category": CATEGORY_DEPLOYMENTS,
    "resource_type": "Kustomizations",
}

FLUX_HELMRELEASE = {
    "group": "helm.toolkit.fluxcd.io",
    "version": "v2",
    "plural": "helmreleases",
    "kind": "HelmRelease",
    "category": CATEGORY_DEPLOYMENTS,
    "resource_type": "Helm Releases",
}

FLUX_FLUXINSTANCE = {
    "group": "fluxcd.controlplane.io",
    "version": "v1",
    "plural": "fluxinstances",
    "kind": "FluxInstance",
    "category": CATEGORY_DEPLOYMENTS,
    "resource_type": "Flux Instances",
}

FLUX_RESOURCESET = {
    "group": "fluxcd.controlplane.io",
    "version": "v1",
    "plural": "resourcesets",
    "kind": "ResourceSet",
    "category": CATEGORY_DEPLOYMENTS,
    "resource_type": "Resource Sets",
}

# Automation: image update automation (image.toolkit.fluxcd.io) and
# incoming webhooks (notification.toolkit.fluxcd.io)
FLUX_IMAGEREPOSITORY = {
    "group": "image.toolkit.fluxcd.io",
    "version": "v1",
    "plural": "imagerepositories",
    "kind": "ImageRepository",
    "category": CATEGORY_AUTOMATION,
    "resource_type": "Image Repositories",
}

FLUX_IMAGEPOLICY = {
    "group": "image.toolkit.fluxcd.io",
    "version": "v1",
    "plural": "imagepolicies",
    "kind": "ImagePolicy",
    "category": CATEGORY_AUTOMATION,
    "resource_type": "Image Policies",
}

FLUX_IMAGEUPDATEAUTOMATION = {
    "group": "image.toolkit.fluxcd.io",
    "version": "v1",
    "plural": "imageupdateautomations",
    "kind": "ImageUpdateAutomation",
    "category": CATEGORY_AUTOMATION,
    "resource_type": "Image Update Automations",
}

FLUX_RECEIVER = {
    "group": "notification.toolkit.fluxcd.io",
    "version": "v1",
    "plural": "receivers",
    "kind": "Receiver",
    "category": CATEGORY_AUTOMATION,
    "resource_type": "Receivers",
}

# Reports: the Flux Operator keeps one cluster-wide FluxReport (named "flux")
# in its own namespace.  It reports on Flux itself, so it sits with the
# controllers, and it is always read from the controller namespace (see
# CONTROLLER_NAMESPACE_KINDS).
FLUX_FLUXREPORT = {
    "group": "fluxcd.controlplane.io",
    "version": "v1",
    "plural": "fluxreports",
    "kind": "FluxReport",
    "category": CATEGORY_CONTROLLERS,
    "resource_type": "Flux Reports",
}

# Kinds read from the controller namespace, whatever namespace and label
# selector the entry watches: the operator creates the FluxReport itself,
# without user labels.
CONTROLLER_NAMESPACE_KINDS = frozenset({"FluxReport"})

# Grouped lists
FLUX_SOURCES = [
    FLUX_ARTIFACTGENERATOR,
    FLUX_BUCKET,
    FLUX_EXTERNALARTIFACT,
    FLUX_GITREPOSITORY,
    FLUX_HELMCHART,
    FLUX_HELMREPOSITORY,
    FLUX_OCIREPOSITORY,
    FLUX_RESOURCESETINPUTPROVIDER,
]

FLUX_DEPLOYMENTS = [
    FLUX_FLUXINSTANCE,
    FLUX_HELMRELEASE,
    FLUX_KUSTOMIZATION,
    FLUX_RESOURCESET,
]

FLUX_AUTOMATION = [
    FLUX_IMAGEPOLICY,
    FLUX_IMAGEREPOSITORY,
    FLUX_IMAGEUPDATEAUTOMATION,
    FLUX_RECEIVER,
]

FLUX_REPORTS = [
    FLUX_FLUXREPORT,
]

# All resources
FLUX_RESOURCES = FLUX_SOURCES + FLUX_DEPLOYMENTS + FLUX_AUTOMATION + FLUX_REPORTS

# Sensor states
STATE_READY = "ready"
STATE_NOT_READY = "not_ready"
STATE_PROGRESSING = "progressing"
STATE_SUSPENDED = "suspended"
STATE_UNKNOWN = "unknown"
STATE_DEGRADED = "degraded"

# Every state the Status sensor can have (enum sensor options).  "unknown" is
# not listed: the sensor reports no value then, which Home Assistant shows as
# its own `unknown` state.
STATUS_OPTIONS = [
    STATE_READY,
    STATE_NOT_READY,
    STATE_PROGRESSING,
    STATE_SUSPENDED,
    STATE_DEGRADED,
]

# ---------------------------------------------------------------------------
# FluxCD controller component definitions
# These are Kubernetes Deployments in the controller namespace
# (CONF_CONTROLLER_NAMESPACE, flux-system by default).
# ---------------------------------------------------------------------------

# Kept for code that imported it; the namespace in use comes from the settings.
FLUX_CONTROLLER_NAMESPACE = DEFAULT_CONTROLLER_NAMESPACE

FLUX_CONTROLLER_NAMES = [
    "source-controller",
    "kustomize-controller",
    "helm-controller",
    "notification-controller",
    "image-reflector-controller",
    "image-automation-controller",
    "source-watcher",
    # Flux Operator (optional); installed in the controller namespace
    "flux-operator",
]

# Flux Operator kinds have no spec.interval; the interval is set with this
# annotation on the object.
ANNOTATION_RECONCILE_EVERY = "fluxcd.controlplane.io/reconcileEvery"

# Setting this Flux Operator annotation to "disabled" stops reconciliation
# (for a FluxReport: the report stops being updated).
ANNOTATION_RECONCILE = "fluxcd.controlplane.io/reconcile"
RECONCILE_DISABLED = "disabled"

# How long a resource kind confirmed as not installed is skipped before the
# cluster is asked about it again.
MISSING_CRD_RECHECK_SECONDS = 600
