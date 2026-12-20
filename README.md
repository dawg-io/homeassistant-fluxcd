# Home Assistant integration for FluxCD GitOps status and resources

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)
[![GitHub Release](https://img.shields.io/github/v/release/dawg-io/homeassistant-fluxcd?style=for-the-badge&color=green)](https://github.com/dawg-io/homeassistant-fluxcd/releases)
[![License](https://img.shields.io/github/license/dawg-io/homeassistant-fluxcd?style=for-the-badge&color=green)](https://github.com/dawg-io/homeassistant-fluxcd/blob/main/LICENSE)
[![Downloads](https://img.shields.io/github/downloads/dawg-io/homeassistant-fluxcd/total?style=for-the-badge&color=green&label=Downloads)](https://github.com/dawg-io/homeassistant-fluxcd/releases)

A custom Home Assistant integration that monitors **FluxCD resources in Kubernetes** using **kubernetes-asyncio**. It exposes FluxCD resource status as Home Assistant sensor entities, each appearing as its own top-level device in the HA device registry.

## Contents

- [Installation](#installation)
  - [Before you start](#before-you-start)
  - [Step 1 — Install the integration](#step-1--install-the-integration)
  - [Step 2 — Choose how Home Assistant reaches your cluster](#step-2--choose-how-home-assistant-reaches-your-cluster)
  - [Step 3 — Apply the Kubernetes RBAC](#step-3--apply-the-kubernetes-rbac)
  - [Step 4 — Add the integration in Home Assistant](#step-4--add-the-integration-in-home-assistant)
  - [Changing settings later](#changing-settings-later)
  - [Troubleshooting](#troubleshooting)
- [Features](#features)
- [Companion Lovelace Card](#companion-lovelace-card)
- [Supported Flux versions](#supported-flux-versions)
- [Resource Categories](#resource-categories)
- [Sensor States](#sensor-states)
- [Entity Attributes and Diagnostic Sensors](#entity-attributes-and-diagnostic-sensors)
- [How It Works](#how-it-works)
- [Lovelace Dashboard Examples](#lovelace-dashboard-examples)
- [Project Structure](#project-structure)
- [License](#license)

---

## Installation

### Before you start

| Requirement | Notes |
|---|---|
| Home Assistant 2024.9.1 or newer | Any install type (OS, Container, Supervised, Core) |
| Python 3.11+ | Already bundled with supported Home Assistant versions |
| A Kubernetes cluster running FluxCD | Built against the Flux v2.10 CRDs; see [Supported Flux versions](#supported-flux-versions). The Flux Operator is optional |
| Network access to the Kubernetes API server | From the machine running Home Assistant |
| `kubernetes-asyncio` | Installed automatically by Home Assistant |

### Step 1 — Install the integration

#### HACS (recommended)

1. In HACS, open the three-dot menu → **Custom repositories**
2. Add this repository with the category **Integration**
3. Search for **FluxCD** in HACS and install it
4. Restart Home Assistant

#### Manual

1. Download `fluxcd_k8s.zip` from the [latest release](https://github.com/dawg-io/homeassistant-fluxcd/releases/latest)
2. Delete any old `custom_components/fluxcd_k8s` folder, then unzip the file into a new `custom_components/fluxcd_k8s` folder in your Home Assistant config directory (next to `configuration.yaml`):
   ```bash
   rm -rf /path/to/homeassistant/custom_components/fluxcd_k8s
   unzip fluxcd_k8s.zip -d /path/to/homeassistant/custom_components/fluxcd_k8s
   ```
3. Restart Home Assistant

### Step 2 — Choose how Home Assistant reaches your cluster

| Access mode | Use when | What you need |
|---|---|---|
| **In-Cluster** | Home Assistant runs as a pod inside the cluster | Nothing — the pod's service account is used automatically |
| **Kubeconfig File** | Home Assistant runs outside the cluster (HA OS, Container, Supervised, Core) | A kubeconfig file that Home Assistant can read |

**In-Cluster** mode needs no further file setup — skip to [Step 3](#step-3--apply-the-kubernetes-rbac).

#### Where to put the kubeconfig file

Copy your kubeconfig into the Home Assistant **config directory** (the folder that holds `configuration.yaml`, usually `/config`) and name it `kubeconfig`:

```bash
# Docker / HA Container install, from a machine that has cluster access:
docker cp ~/.kube/config homeassistant:/config/kubeconfig

# HA OS / Supervised: copy it in with the Samba, SSH, Terminal,
# or File Editor add-on instead — the destination is the same.
```

Then either **leave the Kubeconfig Path field empty** (the file is found automatically) or set it to `/config/kubeconfig`.

> **Why the config directory, not `~`?** On HA OS, Supervised, and Container installs, Home Assistant runs inside its own container, where `~` resolves to *that container's* home directory (typically `/root`) — not to anything the Samba, SSH & Terminal, File Editor, or Studio Code Server add-ons can see. There is no supported way to place a file there, so a kubeconfig "copied to `~/.kube/config`" through any of those add-ons never actually reaches it. `/config` is the one directory every add-on shares with Home Assistant, and it also survives container recreation and updates, which `~` would not even if it were reachable.

#### What the Kubeconfig Path field accepts

| Value | Result |
|---|---|
| _(empty)_ | The default locations below are searched |
| `/config/kubeconfig` | That exact file is used — **recommended for HA OS, Supervised, and Container** |
| `~/.kube/config` | `~` expands to the home directory of the *Home Assistant process*. Reliable only on Core (pip/venv) installs, where that's your own user account — see the callout above for why it fails on HA OS/Supervised/Container |
| `$MY_DIR/kubeconfig` | Environment variables are expanded |
| `/config/.kube` | A directory — it is searched for `config`, `kubeconfig`, `kubeconfig.yaml`, `kubeconfig.yml` (also inside a `.kube` subdirectory) |
| `/config/a.yaml:/config/b.yaml` | Multiple `:`-separated files, merged the same way the `KUBECONFIG` environment variable works |

#### Default search order (empty path)

1. The `KUBECONFIG` environment variable — if it names any existing file, **all** of its entries are used and merged, so a split cluster/credentials setup keeps working
2. The Home Assistant config directory: `.kube/` inside it, then the directory itself — e.g. `/config/.kube/`, then `/config/`
3. `~/.kube/`, then `~/`
4. `/config/.kube/`, `/config/`, `/root/.kube/`, `/root/` — skipped where they repeat the config directory from step 2

In each directory the first match of `config`, `kubeconfig`, `kubeconfig.yaml`, or `kubeconfig.yml` is used. The chosen file is written to the debug log.

#### Kubeconfig requirements

- Service account tokens, client certificates, and basic auth all work out of the box.
- `exec:` credential plugins (`aws eks get-token`, `gke-gcloud-auth-plugin`, and similar) only work if that binary exists **inside** the Home Assistant container — usually it does not. Use a service account token instead (see the next step).
- The API server address must be reachable from Home Assistant, and its certificate must validate — embed `certificate-authority-data` in the kubeconfig if you use a private CA. `insecure-skip-tls-verify: true` in the kubeconfig turns the certificate check off (only for test clusters).

### Step 3 — Apply the Kubernetes RBAC

The integration only needs read-only access. First edit the service account in **both** bindings in `rbac.yaml` (the `ClusterRoleBinding` and the `RoleBinding`) to match the one Home Assistant authenticates as — the default is `home-assistant` in the `default` namespace. Then apply the manifest:

```bash
kubectl apply -f rbac.yaml
```

This creates a `ClusterRole` named `fluxcd-hass-reader` with `get`, `list`, and `watch` permissions on:

- `gitrepositories`, `helmrepositories`, `helmcharts`, `buckets`, `ocirepositories`, `externalartifacts` (`source.toolkit.fluxcd.io`)
- `artifactgenerators` (`source.extensions.fluxcd.io`)
- `kustomizations` (`kustomize.toolkit.fluxcd.io`)
- `helmreleases` (`helm.toolkit.fluxcd.io`)
- `imagerepositories`, `imagepolicies`, `imageupdateautomations` (`image.toolkit.fluxcd.io`)
- `receivers` (`notification.toolkit.fluxcd.io`)
- `fluxinstances`, `resourcesets`, `resourcesetinputproviders`, `fluxreports` (`fluxcd.controlplane.io`)

It also creates a `Role` named `fluxcd-hass-controllers-reader` in the `flux-system` namespace with `get` and `list` on `deployments` (`apps`). That is what **controller monitoring** (source-controller, kustomize-controller, flux-operator, etc.) reads, and it is limited to that one namespace. If Flux runs in another namespace, change both `namespace: flux-system` lines of the `Role` and `RoleBinding` to it and set the same namespace as the **Controller Namespace** in [Step 4](#step-4--add-the-integration-in-home-assistant). If you do not want controller entities, delete the `Role` and its `RoleBinding` from the manifest; the integration still starts without them.

> **Upgrading from an older `rbac.yaml`?** Apply the new one. It adds the image automation kinds, `Receiver` and `FluxReport`; `ArtifactGenerator` moved to its own API group; and the Deployments rule is now included instead of being a manual step.

### Step 4 — Add the integration in Home Assistant

1. Go to **Settings → Devices & Services**
2. Click **+ ADD INTEGRATION**
3. Search for **FluxCD**
4. Fill in the form:

| Field | Description | Default |
|---|---|---|
| **Access Mode** | `In-Cluster` when Home Assistant runs inside Kubernetes, otherwise `Kubeconfig File` | Kubeconfig File |
| **Kubeconfig Path** | Path to the kubeconfig file — see [Step 2](#step-2--choose-how-home-assistant-reaches-your-cluster). Leave empty to auto-detect | _(empty)_ |
| **Namespace** | Namespace to monitor; leave empty for all namespaces | _(all namespaces)_ |
| **Scan Interval** | Poll frequency in seconds (minimum 10, maximum 3600) | 60 |
| **Label Selector** | Optional Kubernetes label selector, e.g. `app=myapp` | _(none)_ |
| **Controller Namespace** | Namespace where the Flux controllers and the Flux Operator run. Controller entities and the Flux Report are read from here | `flux-system` |

You can add the integration more than once — for example one entry per namespace or per label selector.

### Changing settings later

Open **Settings → Devices & Services → FluxCD** and click **Configure** on the entry to change the **Scan Interval**, **Namespace**, **Label Selector** or **Controller Namespace** without removing and re-adding the integration. Saving changed settings reloads the entry (saving without a change does nothing); entities and their history stay.

- A namespace must be a valid Kubernetes namespace name (lowercase letters, digits and `-`); leave **Namespace** empty to watch all namespaces. The **Controller Namespace** cannot be empty. Spaces around any value are removed (the first setup form checks the same way).
- If the entry had failed to set up (say the cluster was unreachable), saving the settings tries to set it up again.
- A new **Label Selector** is checked against the cluster before it is saved: a selector the cluster rejects shows an error on the form. If Home Assistant has no permission to run the check, the selector is saved unchecked.
- Two entries cannot watch the same cluster, namespace and label selector.
- The **Access Mode** and **Kubeconfig Path** cannot be changed here; to connect differently, add a new entry.
- Narrowing the **Namespace** or **Label Selector** (or moving the **Controller Namespace**) removes the devices of resources that are no longer watched, a few polls after saving (see [Deleted resources](#deleted-resources)).

### Troubleshooting

| Message or symptom | What to do |
|---|---|
| *No kubeconfig file was found* | The error names the exact path it looked for, including what `~` or `$VARS` expanded to — check that against where you actually put the file. Otherwise copy the file to `/config/kubeconfig` and use that. |
| `~/.kube/config` doesn't work, but `/config/kubeconfig` does | Expected on HA OS, Supervised, and Container — see [Where to put the kubeconfig file](#where-to-put-the-kubeconfig-file). `~` resolves inside the Home Assistant container itself, which none of the file-access add-ons can reach. `/config/kubeconfig` is the reliable path on every install type. |
| *Failed to connect to the Kubernetes cluster* | The kubeconfig was found but the cluster could not be reached. Check the API server URL, the certificate, and that the credentials have not expired. |
| No **Flux Report** device | The report is read from the **Controller Namespace** (`flux-system` by default), whatever **Namespace** and **Label Selector** are set. Check that the Flux Operator runs there and that `rbac.yaml` allows `fluxreports`. |
| No controller entities | Apply the current `rbac.yaml` — it includes the `flux-system` Deployments `Role` — and check the service account in its `RoleBinding` ([Step 3](#step-3--apply-the-kubernetes-rbac)). If Flux runs in another namespace, set it as the **Controller Namespace** ([Changing settings later](#changing-settings-later)) and move the `Role` and `RoleBinding` there. |
| A resource type is missing | Turn on debug logging (below) and look for that type. *"CRD is not available on this cluster"* means it is not installed: it is skipped and checked again every 10 minutes (`ArtifactGenerator` needs the optional `source-watcher` component; `ImageRepository`, `ImagePolicy` and `ImageUpdateAutomation` need the optional image controllers; `FluxInstance`, `ResourceSet`, `ResourceSetInputProvider` and `FluxReport` need the Flux Operator). A warning *"Failed to fetch … resources"* is usually missing permissions: re-apply the current `rbac.yaml`. A warning that the API versions *"could not be looked up"* means the cluster refused the version lookup; it is tried again on the next poll. If you set a **Namespace**, check that it exists. |

#### Diagnostics download

For a bug report, download the diagnostics: **Settings → Devices & Services → FluxCD → ⋮ → Download diagnostics** for the whole entry, or **Download diagnostics** on one resource's device page. The file holds the entry's settings (the kubeconfig path is replaced with `**REDACTED**`), the integration and `kubernetes-asyncio` versions, the last poll's result and the type of its error (never the error's text, which can hold the server address or file paths), which API versions are in use and which resource types were skipped, and for each resource its state, reason, message, conditions, generation and attributes.

The kubeconfig's contents, its tokens and the API server address are never collected. Flux messages and attributes such as repository URLs are free text, though, and they are kept: credentials that look like credentials inside them are replaced with `**REDACTED**` on a best-effort basis: user names and passwords in URLs, URL query strings (signed links), whole `Authorization` values, `Bearer` / `Basic` / `Digest` / `Negotiate` / `NTLM` credentials, `token=`, `password=`, `secret=`-style pairs, and your kubeconfig path wherever it appears. A message can still hold something the scrubber does not recognise (an address, say), and resource names, namespaces and repository addresses stay, so read the file before posting it publicly.

Enable debug logging to see which kubeconfig file was chosen and which resources were fetched:

```yaml
# configuration.yaml
logger:
  default: warning
  logs:
    custom_components.fluxcd_k8s: debug
```

## Features

- **Async-first design** using `kubernetes-asyncio`
- **DataUpdateCoordinator** for efficient polling
- **Config flow** for easy UI-based setup, and an **options flow** to change it
- Monitors **17 FluxCD CRD resource types** across Sources, Deployments, Automation and the Flux Operator's cluster report
- **Controller monitoring** — monitors FluxCD controller Deployments (source-controller, kustomize-controller, helm-controller, notification-controller, image-reflector-controller, image-automation-controller, source-watcher, flux-operator)
- **Follows the API version your cluster serves** — if a resource is not served at the version this integration expects, it asks the cluster which version to use
- Supports **in-cluster** and **kubeconfig** authentication
- **Namespace scoping** — monitor a single namespace or all namespaces
- **Label selector** filtering for targeted monitoring
- **Configurable scan interval**
- **Settings can change later** with the **Configure** button
- **Deleted resources are cleaned up** — their devices and entities go away instead of staying `unknown`
- **Diagnostics download** for bug reports, with credentials scrubbed
- **Grouped and per-resource-type fetch functions** for flexible querying

## Companion Lovelace Card

The [**fluxcd-topology-card**](https://github.com/dawg-io/fluxcd-topology-card) is an optional companion custom card for Home Assistant dashboards. It visualizes the relationships between FluxCD resources (GitRepositories, HelmRepositories, HelmCharts, HelmReleases, Kustomizations, and more) as an interactive topology graph directly in your Lovelace UI.

It is built to work alongside this integration and enhances the monitoring experience by providing a graphical overview of your FluxCD resource dependencies — but it is entirely optional and not required for this integration to function.

Repository: [fluxcd-topology-card on GitHub](https://github.com/dawg-io/fluxcd-topology-card)

## Supported Flux versions

The resource definitions are checked against the CRDs shipped with **Flux v2.10** and **Flux Operator v0.65**.

Each resource is first requested at the API version in the tables below. If the cluster answers "not found" for that version, the integration asks the cluster which version it does serve and uses that from then on, so an older or newer Flux release keeps working when only the API version differs. The version in use is written to the log at info level when it differs.

## Resource Categories

### Sources

| Resource | API Group / Version | Purpose |
|---|---|---|
| ArtifactGenerator | `source.extensions.fluxcd.io/v1beta1` | Combine or split sources into ExternalArtifacts (needs the optional `source-watcher` component) |
| Bucket | `source.toolkit.fluxcd.io/v1` | S3-compatible bucket source |
| ExternalArtifact | `source.toolkit.fluxcd.io/v1` | Artifact produced by an ArtifactGenerator or a third-party controller |
| GitRepository | `source.toolkit.fluxcd.io/v1` | Source sync status, last fetched commit |
| HelmChart | `source.toolkit.fluxcd.io/v1` | Helm chart source tracking |
| HelmRepository | `source.toolkit.fluxcd.io/v1` | Helm repo sync status |
| OCIRepository | `source.toolkit.fluxcd.io/v1` | OCI artifact source |
| ResourceSetInputProvider | `fluxcd.controlplane.io/v1` | Input provider for ResourceSets |

### Deployments

| Resource | API Group / Version | Purpose |
|---|---|---|
| FluxInstance | `fluxcd.controlplane.io/v1` | Flux operator instance status |
| HelmRelease | `helm.toolkit.fluxcd.io/v2` | Helm chart deployment status |
| Kustomization | `kustomize.toolkit.fluxcd.io/v1` | Deployment reconcile status, last applied revision |
| ResourceSet | `fluxcd.controlplane.io/v1` | Templated resource deployment |

### Automation

| Resource | API Group / Version | Purpose |
|---|---|---|
| ImagePolicy | `image.toolkit.fluxcd.io/v1` | Picks the latest image tag by a semver, numerical or alphabetical rule |
| ImageRepository | `image.toolkit.fluxcd.io/v1` | Scans a container registry for tags |
| ImageUpdateAutomation | `image.toolkit.fluxcd.io/v1` | Commits new image tags to Git and pushes them |
| Receiver | `notification.toolkit.fluxcd.io/v1` | Webhook that tells Flux to reconcile now (GitHub, GitLab, generic, …) |

The image kinds need the optional `image-reflector-controller` and `image-automation-controller` components. `Alert` and `Provider` are not included: they have no status in Flux, so there is nothing to report.

### Controllers

| Resource | Source | Purpose |
|---|---|---|
| FluxReport | `fluxcd.controlplane.io/v1` | The Flux Operator's report on the whole Flux installation: version, controller health, cluster sync and failing resources. Needs the Flux Operator |
| ControllerComponent | Kubernetes Deployment (`apps/v1`) | FluxCD controller Deployment health (source-controller, kustomize-controller, helm-controller, notification-controller, image-reflector-controller, image-automation-controller, source-watcher, flux-operator). Only the controllers installed in your cluster appear |

## Sensor States

Each FluxCD resource is represented as a sensor entity with one of these states:

- `ready` — The resource is reconciled and healthy
- `not_ready` — The resource has failed (`Ready` is `False`, or it is `Stalled`). This includes a failing resource that Flux keeps retrying
- `progressing` — The resource is reconciling and has not failed (`Reconciling` is `True` while `Ready` is not yet known), or it was ready but its spec changed and the controller has not reported on the new spec yet (reason `GenerationNotObserved`)
- `suspended` — The resource is suspended (`spec.suspend: true`)
- `degraded` — Something works but not everything: some but not all controller replicas are available (ControllerComponent), or Flux is healthy but some of its resources are failing (FluxReport)
- `unknown` — The resource status cannot be determined

The Status sensor is an **enum sensor**: Home Assistant knows the full list of states (`ready`, `not_ready`, `progressing`, `suspended`, `degraded`; `unknown` is Home Assistant's own "no value" state). The stored state values are the same as before, so automations, templates and `state:` conditions keep working; the UI shows them as words (*Ready*, *Not ready*, …), and the entity now carries `device_class: enum` and an `options` list.

> **Changed:** earlier versions reported a failing resource as `progressing` for as long as Flux kept retrying it. It now reports `not_ready`, which is what `flux get` shows. If an automation waits for `progressing` to spot trouble, switch it to `not_ready`.

## Entity Attributes and Diagnostic Sensors

Each FluxCD resource has a primary **Status** sensor with state attributes, plus several **Diagnostic** sensors that surface low-level detail. Diagnostic sensors appear in the "Diagnostic" section of the HA device page.

### Common Attributes (all resource types — primary Status sensor)

- `category` — Resource category (`sources`, `deployments`, `automation`, `controllers`)
- `kind` — Resource type (GitRepository, Kustomization, etc.)
- `namespace` — Kubernetes namespace
- `resource_name` — Resource name
- `suspended` — Whether the resource is suspended
- `message` — Status message from the Ready condition
- `reason` — Reason from the Ready condition
- `ready_changed_at` — When the `Ready` condition last changed (the `Available` condition for controllers)
- `reconcile_time` — **Deprecated**, same value as `ready_changed_at`. Despite its name it was never the time of the last reconcile; it will be removed in a later release, so switch dashboards and automations to `ready_changed_at`

Times Flux records itself, where the resource has them:

- `last_reconciled`, `last_reconciled_status` — When the last reconciliation ran and how it ended (`Kustomization`, `FluxInstance`, `ResourceSet`; from `status.history`)
- `last_deployed` — When Helm last deployed the newest release (`HelmRelease`; this changes on an install, upgrade or rollback, not on every reconcile)
- `artifact_updated_at` — When the source's artifact last changed (`GitRepository`, `HelmRepository`, `HelmChart`, `Bucket`, `OCIRepository`, `ExternalArtifact`)

### Common Diagnostic Sensors (all resource types)

- `Ready Condition` — Boolean value of the `Ready` condition
- `Observed Generation` — Last observed generation from status

### GitRepository

**Primary attributes:**
- `url` — Git repository URL
- `branch` / `tag` / `semver` / `commit` — Git reference details
- `summary` — Human-readable summary (e.g., `"my-repo main from https://github.com/org/repo"`)

**Diagnostic sensors:**
- `Interval` — Sync interval
- `Artifact Revision` — Last fetched artifact revision

### Kustomization

**Primary attributes:**
- `path` — Kustomize path
- `prune` — Whether pruning is enabled
- `source` — Formatted source reference (e.g., `"GitRepository/flux-system/my-repo"`)
- `source_ref_kind` / `source_ref_name` / `source_ref_namespace` — Source reference details
- `source_entity_id` / `source_device_id` — HA entity/device IDs for the linked source (resolved at runtime)
- `summary` — Human-readable summary

**Diagnostic sensors:**
- `Interval` — Reconciliation interval
- `Last Applied Revision` — Last successfully applied revision

### HelmRelease

**Primary attributes:**
- `chart_name` — Chart name from the spec; for a `spec.chartRef` release, the name from the latest Helm release
- `chart_version` — Version (or version range) the spec asks for; when the spec sets none, the version of the currently deployed release
- `source` — Formatted source reference
- `source_ref_kind` / `source_ref_name` / `source_ref_namespace` — Chart source reference (for inline `spec.chart.spec.sourceRef`: HelmRepository, GitRepository or Bucket)
- `chart_ref_kind` / `chart_ref_name` / `chart_ref_namespace` — Direct chart reference (`spec.chartRef`: OCIRepository, HelmChart or ExternalArtifact)
- `source_entity_id` / `source_device_id` — Resolved HA entity/device for the source
- `chart_entity_id` / `chart_device_id` — Resolved HA entity/device for the referenced chart (when `chart_ref_kind` is set)
- `summary` — Human-readable summary

**Diagnostic sensors:**
- `Interval` — Reconciliation interval
- `Last Applied Revision` — Chart version of the currently deployed Helm release, read from `status.history`. Empty when nothing is deployed (failed first install, uninstalled)

### HelmRepository

**Primary attributes:**
- `url` — Helm repository URL
- `repo_type` — Repository type (default, oci)
- `summary` — Human-readable summary

**Diagnostic sensors:**
- `Interval` — Sync interval
- `Artifact Revision` — Last fetched artifact revision

### HelmChart

**Primary attributes:**
- `chart` — Chart name
- `version` — Version constraint
- `source` — Formatted source reference
- `source_ref_kind` / `source_ref_name` / `source_ref_namespace` — Source reference
- `source_entity_id` / `source_device_id` — Resolved HA entity/device for the source
- `summary` — Human-readable summary

**Diagnostic sensors:**
- `Interval` — Sync interval
- `Artifact Revision` — Fetched chart revision

### Bucket

**Primary attributes:**
- `bucket_name` — S3 bucket name
- `endpoint` — Bucket endpoint URL
- `provider` — Cloud provider (aws, gcp, generic)
- `region` — Bucket region
- `prefix` — Object prefix filter
- `summary` — Human-readable summary

**Diagnostic sensors:**
- `Interval` — Sync interval
- `Artifact Revision` — Fetched artifact revision

### OCIRepository

**Primary attributes:**
- `url` — OCI repository URL
- `tag` / `semver` / `digest` — OCI reference details
- `summary` — Human-readable summary

**Diagnostic sensors:**
- `Interval` — Sync interval
- `Artifact Revision` — Fetched artifact revision

### FluxInstance

**Primary attributes:**
- `distribution_version` — Flux distribution version
- `distribution_registry` — Flux distribution registry
- `cluster_domain` — Cluster domain
- `summary` — Human-readable summary (e.g., `"FluxCD 2.x"`)

**Diagnostic sensors:**
- `Last Applied Revision` — Last successfully applied revision

### ResourceSet

**Primary attributes:**
- `input_providers` — Every entry of `spec.inputsFrom`: `ResourceSetInputProvider/<name>` for a named provider, `ResourceSetInputProvider (selector)` for one chosen by label
- `source` — The first named input provider
- `source_ref_kind` / `source_ref_name` — That provider's reference details
- `source_entity_id` / `source_device_id` — Resolved HA entity/device for that provider
- `summary` — Human-readable summary

**Diagnostic sensors:**
- `Interval` — Value of the `fluxcd.controlplane.io/reconcileEvery` annotation; unknown when the annotation is not set

### ArtifactGenerator

**Primary attributes:**
- `sources` — The sources it reads, e.g. `GitRepository/app-repo`
- `artifacts` — Names of the artifacts it is configured to produce
- `summary` — Human-readable summary

**Diagnostic sensors:**
- `Generated Artifacts` — Number of ExternalArtifacts it currently manages

### ExternalArtifact

**Primary attributes:**
- `source` — The object that produces the artifact, e.g. `ArtifactGenerator/my-generator`
- `source_ref_kind` / `source_ref_name` / `source_ref_namespace` — That object's reference details
- `source_entity_id` / `source_device_id` — Resolved HA entity/device for it
- `summary` — Human-readable summary

**Diagnostic sensors:**
- `Artifact Revision` — Revision of the stored artifact

### ResourceSetInputProvider

**Primary attributes:**
- `provider_type` — Provider type (`Static`, `GitHubPullRequest`, `OCIArtifactTag`, …)
- `url` — URL the provider reads from (not set for `Static` and `ExternalArtifact` providers)
- `exported_inputs` — Number of inputs it currently exports
- `summary` — Human-readable summary

### ImageRepository

**Primary attributes:**
- `image` — The image being scanned (`spec.image`)
- `canonical_image_name` — The image name with registry and path filled in
- `provider` — Registry authentication provider (`generic`, `aws`, `azure`, `gcp`)
- `latest_tags` — A small sample of tags from the last scan
- `summary` — Human-readable summary (e.g., `"podinfo: 42 tags from ghcr.io/stefanprodan/podinfo"`)

**Diagnostic sensors:**
- `Interval` — Scan interval
- `Tag Count` — Number of tags found in the last scan
- `Last Scan` — When the last scan ran

### ImagePolicy

**Primary attributes:**
- `latest_image` — The image the policy picked, as `name:tag` (with `@digest` when digest reflection is on)
- `latest_tag` — The tag the policy picked
- `previous_tag` — The tag it picked before that
- `policy` — The rule, e.g. `semver >=6.0.0`, `numerical desc`, `alphabetical asc`
- `image_repository` — The ImageRepository it reads, e.g. `ImageRepository/podinfo`
- `source_ref_kind` / `source_ref_name` / `source_ref_namespace` — That repository's reference details
- `source_entity_id` / `source_device_id` — Resolved HA entity/device for the ImageRepository
- `summary` — Human-readable summary (e.g., `"podinfo → 6.5.4"`)

**Diagnostic sensors:**
- `Latest Tag` — The tag the policy picked

### ImageUpdateAutomation

**Primary attributes:**
- `source` — The Git source it commits to, e.g. `GitRepository/fleet`
- `source_ref_kind` / `source_ref_name` / `source_ref_namespace` — That source's reference details
- `source_entity_id` / `source_device_id` — Resolved HA entity/device for the GitRepository
- `checkout_branch` — Branch set in `spec.git.checkout`; not set when the automation uses the GitRepository's own reference
- `push_branch` — Branch set in `spec.git.push.branch`
- `push_refspec` — Refspec set in `spec.git.push.refspec`
- `update_path` — Folder whose manifests it updates
- `summary` — Human-readable summary (e.g., `"apps pushes to main from GitRepository/fleet"`); it names a branch only when the automation's own settings say where it pushes

**Diagnostic sensors:**
- `Interval` — How often the automation runs
- `Last Run` — When the automation last ran
- `Last Push Commit` — Commit SHA of the last push
- `Last Push Time` — When it last pushed

### Receiver

**Primary attributes:**
- `receiver_type` — Webhook sender type (`github`, `gitlab`, `generic`, `generic-hmac`, …)
- `events` — Event types it handles
- `resources` — What it tells Flux to reconcile: `Kind/name`, `Kind/namespace/name`, or `Kind/namespace/* (key=value,…)` for a label selector
- `summary` — Human-readable summary (e.g., `"github (github)"`)

The webhook path (`status.webhookPath`) is not shown: it is made from the Receiver's secret token, and anyone who knows it can call the webhook. Look it up with `kubectl get receiver <name> -n <namespace>` when you need it.

**Diagnostic sensors:**
- `Interval` — How often the Receiver's secret is checked

### FluxReport

The Flux Operator writes one cluster-wide report, named `flux`, in its own namespace (`flux-system` by default). It covers the whole cluster. The integration always reads it from the **Controller Namespace**, without the **Label Selector** (the operator creates the report without user labels), so it appears whatever **Namespace** the entry watches.

**Primary attributes:**
- `distribution_version` — Installed Flux version (e.g., `v2.10.2`)
- `distribution_status` — `Installed`, `Not Installed` or `Unknown`
- `managed_by` — What installed Flux (e.g., `flux-operator`, `flux bootstrap`)
- `operator_version` — Flux Operator version
- `kubernetes_version` / `cluster_platform` / `cluster_nodes` — Kubernetes API server version, platform and node count
- `components_ready` — Ready controllers out of all, e.g. `6/6`
- `components_not_ready` — Names of the controllers that are not ready
- `failing_resources` / `failing_kinds` — Number of failing Flux resources, and how many per kind (e.g., `Kustomization: 2`)
- `suspended_resources` — Number of suspended Flux resources
- `sync_id` / `sync_source` / `sync_path` / `sync_ready` / `sync_status` — The cluster sync set up by the FluxInstance (not set when there is none, or when the operator could not read it)
- `summary` — Human-readable summary (e.g., `"Flux v2.10.2: 6/6 components ready, 2 failing"`)

**Diagnostic sensors:**
- `Flux Version` — Installed Flux version
- `Operator Version` — Flux Operator version
- `Kubernetes Version` — Kubernetes API server version
- `Failing Resources` — Number of failing Flux resources

See [Status Normalization](#status-normalization) for how the report's state is worked out.

### ControllerComponent

FluxCD controller Deployments in the **Controller Namespace** (`flux-system` by default; e.g., source-controller, kustomize-controller, and flux-operator when the Flux Operator runs there) are monitored as `ControllerComponent` resources in the `controllers` category.

**Primary attributes:**
- `desired_replicas` — Expected number of replicas
- `ready_replicas` — Currently ready replicas
- `available_replicas` — Currently available replicas
- `version` — Container image tag (e.g., `v1.10.3`)

**Diagnostic sensors:**
- `Ready Condition` — Boolean value of the `Ready` condition (may be `unknown` if the Deployment only exposes `Available`/`Progressing` conditions)
- `Observed Generation` — Last observed generation
- `Desired Replicas` — Expected replica count
- `Ready Replicas` — Ready replica count
- `Available Replicas` — Available replica count

## How It Works

### Resource Grouping by Category

Resources carry a `category` attribute that is exposed as a sensor attribute:

- **Sources** — Resources that define where configuration comes from (GitRepository, HelmRepository, HelmChart, Bucket, OCIRepository, ArtifactGenerator, ExternalArtifact, ResourceSetInputProvider)
- **Deployments** — Resources that apply configuration to the cluster (FluxInstance, HelmRelease, Kustomization, ResourceSet)
- **Automation** — Resources that react to new images or incoming webhooks (ImageRepository, ImagePolicy, ImageUpdateAutomation, Receiver)
- **Controllers** — The Flux Operator's FluxReport and the FluxCD controller Deployments (source-controller, kustomize-controller, helm-controller, notification-controller, image-reflector-controller, image-automation-controller, source-watcher, flux-operator)

### Querying FluxCD Resources

The integration uses `kubernetes_asyncio.client.CustomObjectsApi` to explicitly fetch each FluxCD resource kind. A kind that answers "not found" is looked up through API discovery (see [Supported Flux versions](#supported-flux-versions)); one that is not installed at all is skipped and checked again after 10 minutes.

- **Namespaced queries**: `list_namespaced_custom_object(group, version, namespace, plural)`
- **Cluster-wide queries**: `list_cluster_custom_object(group, version, plural)`
- **Controller Deployments**: `AppsV1Api.list_namespaced_deployment(namespace=<Controller Namespace>)`
- **FluxReport**: always `list_namespaced_custom_object` in the **Controller Namespace**, without the label selector

**Grouped fetch functions:**
- `async_fetch_sources()` — Fetches all Source category resources
- `async_fetch_deployments()` — Fetches all Deployment category resources
- `async_fetch_automation()` — Fetches all Automation category resources

**Per-resource-type fetch functions:**
- `async_fetch_gitrepositories()`, `async_fetch_helmrepositories()`, `async_fetch_helmcharts()`, `async_fetch_buckets()`, `async_fetch_ocirepositories()`, `async_fetch_artifactgenerators()`, `async_fetch_externalartifacts()`, `async_fetch_resourcesetinputproviders()`
- `async_fetch_kustomizations()`, `async_fetch_helmreleases()`, `async_fetch_fluxinstances()`, `async_fetch_resourcesets()`
- `async_fetch_imagerepositories()`, `async_fetch_imagepolicies()`, `async_fetch_imageupdateautomations()`, `async_fetch_receivers()`
- `async_fetch_fluxreports()`

### Entity Organization

Each FluxCD resource becomes its own top-level **device** in Home Assistant. Each device exposes:
- A primary **Status** sensor (the resource's ready state)
- Several **Diagnostic** sensors (interval, revision, replica counts, etc.)

Device names use the format `{namespace}/{name} ({resource type})`. Including the resource type prevents display name collisions when multiple resource kinds share the same namespace and name (e.g., a HelmRelease and a HelmRepository both named `traefik/traefik`).

Example device names:
- `flux-system/my-repo (Git Repositories)`
- `flux-system/my-app (Kustomizations)`
- `flux-system/flux (Flux Instances)`
- `flux-system/flux (Flux Reports)`
- `flux-system/source-controller (Flux Controller)`

### Status Normalization

FluxCD resources store status in `status.conditions` as a list of condition objects. The integration:

1. Parses all conditions from the resource status
2. Finds the `Ready` condition: `status: "True"` → `ready`, `status: "False"` → `not_ready`
3. Otherwise, a `Stalled` condition that is `True` → `not_ready`
4. Otherwise, a `Reconciling` condition that is `True` → `progressing`
5. Otherwise → `unknown`
6. A `ready` resource whose `metadata.generation` is ahead of `status.observedGeneration` → `progressing` (reason `GenerationNotObserved`): its spec changed and the controller has not reported on the new one yet. Each Flux controller sets `observedGeneration` by its own rules (for example the Kustomization controller sets it when a reconcile ends), and kinds without the field (`FluxInstance`, `ResourceSet`, `ResourceSetInputProvider`, `ArtifactGenerator`, `ExternalArtifact`, `FluxReport`) are not checked. Failures and other states are left as they are
7. Overrides with `suspended` when `spec.suspend: true`
8. Extracts kind-specific attributes from `.spec` and `.status`

Flux sets `Ready` to `Unknown` while it works on a change, so `Ready: False` always means a failure — also while Flux retries it (`Reconciling: True` with reason `ProgressingWithRetry`).

**FluxReport** follows its own rule. The Flux Operator marks the report `Ready` every time it finishes writing it, even when the report says Flux is broken, so the state comes from what the report says:

1. The `fluxcd.controlplane.io/reconcile: disabled` annotation → `suspended` (the report has stopped updating)
2. `Ready` is not `True` → the rule above
3. Flux is not installed → `not_ready`
4. The operator could not collect part of the report (distribution status `Unknown`, no components or no reconcilers listed) → `unknown`. The report only covers what the operator could read. One gap: when the operator fails to read the cluster sync, it leaves the sync out of the report, which looks the same as a cluster with no sync set up, so the state is worked out without it
5. A controller is not ready, or the cluster sync is not ready → `not_ready`
6. Some Flux resources are failing (`Ready: False`, not counting suspended ones or ones only waiting on a dependency) → `degraded`
7. Otherwise → `ready`

When the report's contents set the state, `reason` says why (`DistributionNotInstalled`, `ReportIncomplete`, `ComponentsNotReady`, `SyncNotReady`, `FailingResources`) and `message` gives the details.

Relationship attributes (`source_entity_id`, `chart_entity_id`, …) are left out when the referenced resource is not tracked by the integration, for example because the **Namespace** or **Label Selector** setting leaves it out.

For controller Deployments, status is derived from replica counts and the Deployment's `Available`/`Progressing` conditions. A healthy controller whose Deployment changed (`metadata.generation` ahead of `status.observedGeneration`) shows `progressing` until Kubernetes picks the change up.

### Deleted resources

When a resource is deleted from the cluster, its device and all its entities are removed from Home Assistant, so nothing is left behind as `unknown`.

- The integration only removes a device when it has proof: the cluster must have listed that resource type **completely** (the request succeeded and every item could be read) on **three polls in a row** that all lacked the resource — about three minutes at the default 60-second interval. A resource that Flux deletes and recreates in that time keeps its device.
- A poll that could not read the whole type (no permission, a timeout, the CRD not installed or not found, a list cut short, an item that failed to parse) never counts toward removal. If the resource still shows up in a partly read list, it is still there, so the count starts over. That is why the devices of a resource type you **uninstall** (say the image automation controllers) stay until you delete them yourself.
- To delete a device by hand, open it under **Settings → Devices & Services → FluxCD** and choose **Delete**. That is refused only while the resource is still listed; if it does still exist, the device simply comes back on a later poll.
- If a deleted resource comes back, its device and entities are created again, with the same unique IDs (and normally the same entity IDs).

### Polling

A single `DataUpdateCoordinator` polls all resource kinds on the configured interval. Results are organized by kind for efficient entity lookup. The coordinator is kept on the config entry (`entry.runtime_data`), and changing the settings with **Configure** reloads the entry.

## Lovelace Dashboard Examples

> **Note:** Entity IDs are generated by Home Assistant from the device name
> (`{namespace}/{name} ({resource type})`) and the sensor name (`Status`).
> For example, a GitRepository in namespace `flux-system` named `my-repo` produces
> entity ID `sensor.flux_system_my_repo_git_repositories_status`. A Kustomization
> with the same namespace/name produces `sensor.flux_system_my_repo_kustomizations_status`.
> Adjust the entity IDs below to match your actual cluster resources — you can find
> the exact IDs in **Settings → Devices & Services → FluxCD**.

### Glance Card — Quick Status Overview

Show the ready state of several FluxCD resources at a glance:

```yaml
type: glance
title: FluxCD Status
entities:
  - entity: sensor.flux_system_flux_system_kustomizations_status
    name: flux-system
  - entity: sensor.flux_system_bitnami_helm_repositories_status
    name: bitnami
  - entity: sensor.default_podinfo_helm_releases_status
    name: podinfo
  - entity: sensor.default_apps_kustomizations_status
    name: apps
```

### Entities Card — Deployment Details

List deployment resources with their current state and key attributes:

```yaml
type: entities
title: FluxCD Deployments
entities:
  - entity: sensor.flux_system_flux_system_kustomizations_status
    name: flux-system (Kustomization)
  - entity: sensor.default_apps_kustomizations_status
    name: apps (Kustomization)
  - entity: sensor.default_podinfo_helm_releases_status
    name: podinfo (HelmRelease)
  - entity: sensor.flux_system_flux_flux_instances_status
    name: flux (FluxInstance)
```

### Entity Filter Card — Unhealthy Resources Only

Display a card only when one or more resources are in the `not_ready` state:

```yaml
type: entity-filter
title: FluxCD Issues
entities:
  - sensor.flux_system_flux_system_kustomizations_status
  - sensor.flux_system_bitnami_helm_repositories_status
  - sensor.default_apps_kustomizations_status
  - sensor.default_podinfo_helm_releases_status
state_filter:
  - not_ready
card:
  type: entities
  title: Unhealthy FluxCD Resources
show_empty: false
```

### Conditional Card — Alert on Failure

Show a detailed alert card only when a specific resource is not ready:

```yaml
type: conditional
conditions:
  - condition: state
    entity: sensor.flux_system_flux_system_kustomizations_status
    state: not_ready
card:
  type: entities
  title: "⚠️ FluxCD Alert: flux-system/flux-system"
  entities:
    - entity: sensor.flux_system_flux_system_kustomizations_status
      name: Status
    - type: attribute
      entity: sensor.flux_system_flux_system_kustomizations_status
      attribute: message
      name: Message
    - type: attribute
      entity: sensor.flux_system_flux_system_kustomizations_status
      attribute: reason
      name: Reason
    - type: attribute
      entity: sensor.flux_system_flux_system_kustomizations_status
      attribute: ready_changed_at
      name: Last status change
```

### Markdown Card — Formatted Status Table

Render a dynamic Markdown table with the current status of your resources using HA templates:

```yaml
type: markdown
title: FluxCD Summary
content: |
  | Resource | Kind | Status |
  |----------|------|--------|
  | flux-system/flux-system | Kustomization | {{ states('sensor.flux_system_flux_system_kustomizations_status') }} |
  | flux-system/bitnami | HelmRepository | {{ states('sensor.flux_system_bitnami_helm_repositories_status') }} |
  | default/apps | Kustomization | {{ states('sensor.default_apps_kustomizations_status') }} |
  | default/podinfo | HelmRelease | {{ states('sensor.default_podinfo_helm_releases_status') }} |
```

### Entities Card — GitRepository with Revision

Show the last fetched artifact revision alongside the ready state for source resources:

```yaml
type: entities
title: FluxCD Sources
entities:
  - entity: sensor.flux_system_flux_system_git_repositories_status
    name: flux-system (GitRepository)
  - entity: sensor.flux_system_flux_system_git_repositories_artifact_revision
    name: Artifact Revision
  - entity: sensor.flux_system_flux_system_git_repositories_interval
    name: Sync Interval
  - entity: sensor.flux_system_bitnami_helm_repositories_status
    name: bitnami (HelmRepository)
  - entity: sensor.flux_system_bitnami_helm_repositories_artifact_revision
    name: Artifact Revision
```

> **Tip:** Diagnostic sensor entity IDs follow the pattern `sensor.{namespace}_{name}_{resource_type}_{attribute}`. For example, the `Artifact Revision` diagnostic sensor for the GitRepository `flux-system/flux-system` becomes `sensor.flux_system_flux_system_git_repositories_artifact_revision`.

### FluxCD Component Health Card

Monitor the health of the core Flux controllers in your cluster. Flux runs controllers such as `source-controller`, `kustomize-controller`, `helm-controller`, and `notification-controller` as Deployments in the `flux-system` namespace. Each one appears as a `Flux Controller` device in this integration.

The `FluxInstance` entity (if you use the [flux-operator](https://github.com/controlplaneio-fluxcd/flux-operator)) exposes the overall Flux distribution version and last applied revision. With the Flux Operator, the `flux-system/flux (Flux Reports)` device also sums up the whole installation in one sensor: `ready`, `degraded` when some Flux resources fail, `not_ready` when a controller or the cluster sync is down (see [Status Normalization](#status-normalization)).

Use a **Markdown card** with Jinja2 templates to render a status table with color-coded icons:

```yaml
type: markdown
title: FluxCD Component Health
content: >
  ## FluxCD Controllers {% set ns = namespace(all_ready=true) %} {% set
  resources = [
    ('source-controller',       states('sensor.flux_system_source_controller_flux_controller_status')),
    ('kustomize-controller',    states('sensor.flux_system_kustomize_controller_flux_controller_status')),
    ('helm-controller',         states('sensor.flux_system_helm_controller_flux_controller_status')),
    ('notification-controller', states('sensor.flux_system_notification_controller_flux_controller_status')),
  ] %}

  | Controller | Status |

  |-----------|--------|

  {% for name, state in resources %}{% if state == 'ready' %} | {{ name }} | ✅
  Ready |

  {% elif state == 'not_ready' %}| {{ name }} | ❌ Error |{% set ns.all_ready =
  false %} {% elif state == 'progressing' %}| {{ name }} | ⏳ Reconciling | {%
  elif state == 'suspended' %}| {{ name }} | ⏸ Suspended | {% else %}| {{ name
  }} | ❓ Unknown | {% endif %}{% endfor %}

  {% if ns.all_ready %}✅ All controllers healthy{% else %}⚠️ One or more
  controllers need attention{% endif %}
```

For a card that shows **when each controller's status last changed and its message** (`ready_changed_at` is the time the `Available` condition last changed for a controller, and the time the `Ready` condition last changed for a Flux resource), combine status and attribute rows in an entities card:

```yaml
type: entities
title: FluxCD Controllers
entities:
  - entity: sensor.flux_system_source_controller_flux_controller_status
    name: Source Controller
  - type: attribute
    entity: sensor.flux_system_source_controller_flux_controller_status
    attribute: ready_changed_at
    name: "  Last status change"
  - type: attribute
    entity: sensor.flux_system_source_controller_flux_controller_status
    attribute: message
    name: "  Message"
  - type: divider
  - entity: sensor.flux_system_kustomize_controller_flux_controller_status
    name: Kustomize Controller
  - type: attribute
    entity: sensor.flux_system_kustomize_controller_flux_controller_status
    attribute: ready_changed_at
    name: "  Last status change"
  - type: attribute
    entity: sensor.flux_system_kustomize_controller_flux_controller_status
    attribute: message
    name: "  Message"
  - type: divider
  - entity: sensor.flux_system_helm_controller_flux_controller_status
    name: Helm Controller
  - type: attribute
    entity: sensor.flux_system_helm_controller_flux_controller_status
    attribute: ready_changed_at
    name: "  Last status change"
  - type: attribute
    entity: sensor.flux_system_helm_controller_flux_controller_status
    attribute: message
    name: "  Message"
  - type: divider
  - entity: sensor.flux_system_notification_controller_flux_controller_status
    name: Notification Controller
  - type: attribute
    entity: sensor.flux_system_notification_controller_flux_controller_status
    attribute: ready_changed_at
    name: "  Last status change"
  - type: attribute
    entity: sensor.flux_system_notification_controller_flux_controller_status
    attribute: message
    name: "  Message"
```

To also show the overall **FluxInstance** status (Flux Operator distribution version and last applied revision):

```yaml
type: entities
title: Flux Operator Instance
entities:
  - entity: sensor.flux_system_flux_flux_instances_status
    name: Flux Instance
  - type: attribute
    entity: sensor.flux_system_flux_flux_instances_status
    attribute: distribution_version
    name: Distribution Version
  - entity: sensor.flux_system_flux_flux_instances_last_applied_revision
    name: Last Applied Revision
  - type: attribute
    entity: sensor.flux_system_flux_flux_instances_status
    attribute: ready_changed_at
    name: Last status change
  - type: attribute
    entity: sensor.flux_system_flux_flux_instances_status
    attribute: message
    name: Message
```

> **Note:** Controller entity IDs come from the device name `flux-system/{controller_name} (Flux Controller)`, so they follow the pattern `sensor.flux_system_{controller_name}_flux_controller_status`. Home Assistant shows the exact IDs under **Settings → Devices & Services → FluxCD**; adjust the examples above to match.
>
> To see which controllers run in your cluster:
> ```bash
> kubectl get deployments -n flux-system
> ```
> Optional components such as `image-reflector-controller`, `image-automation-controller`, `source-watcher` and `flux-operator` only appear when they are installed (`flux-operator` only when it runs in the **Controller Namespace**). If Flux runs in another namespace, the device names and entity IDs start with that namespace instead of `flux-system`.

## Project Structure

```
custom_components/fluxcd_k8s/
├── __init__.py        # Integration setup and teardown
├── manifest.json      # Integration metadata and requirements
├── const.py           # Constants, CRD definitions, and category groupings
├── config_flow.py     # Configuration UI flow and options flow (Configure)
├── settings.py        # Entry settings: options over setup data, namespace checks
├── stale.py           # Which devices to remove after their resource was deleted
├── diagnostics.py     # Diagnostics download (entry and device), secrets scrubbed
├── coordinator.py     # DataUpdateCoordinator for polling
├── api.py             # Kubernetes API client with grouped/per-type fetch functions
├── kubeconfig.py      # Kubeconfig path expansion and default-location discovery
├── models.py          # Data models and kind-specific parsing helpers
├── sensor.py          # Sensor entity platform
├── strings.json       # UI strings
└── translations/
    └── en.json        # English translations
```

## License

This project is provided as-is for monitoring FluxCD resources in Home Assistant.
