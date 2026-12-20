"""Sensor platform for FluxCD resources."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, FLUX_RESOURCES, STATUS_OPTIONS
from .coordinator import FluxCDCoordinator
from .models import FluxResource, _get_condition_flag

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

# Map resource kind to its display name for device naming
_KIND_TO_RESOURCE_TYPE: dict[str, str] = {
    crd["kind"]: crd["resource_type"] for crd in FLUX_RESOURCES
}

# Kind-specific icons for the main status sensor
_KIND_ICONS: dict[str, str] = {
    "GitRepository": "mdi:git",
    "HelmRepository": "mdi:package-variant-closed",
    "HelmChart": "mdi:chart-box-outline",
    "HelmRelease": "mdi:package-variant",
    "Kustomization": "mdi:puzzle-outline",
    "OCIRepository": "mdi:docker",
    "Bucket": "mdi:bucket-outline",
    "FluxInstance": "mdi:kubernetes",
    "ResourceSet": "mdi:layers-outline",
    "ArtifactGenerator": "mdi:file-code-outline",
    "ExternalArtifact": "mdi:download-box-outline",
    "ResourceSetInputProvider": "mdi:database-import-outline",
    "ImageRepository": "mdi:image-multiple-outline",
    "ImagePolicy": "mdi:image-check-outline",
    "ImageUpdateAutomation": "mdi:robot-outline",
    "Receiver": "mdi:webhook",
    "FluxReport": "mdi:clipboard-pulse-outline",
    "ControllerComponent": "mdi:cog-outline",
}

# Diagnostic sensors created for every FluxCD resource kind.
# Each entry: (attr_key, display_name_suffix, mdi_icon)
_COMMON_DIAGNOSTIC_SENSORS: list[tuple[str, str, str]] = [
    ("ready_condition", "Ready Condition", "mdi:check-circle-outline"),
    ("observed_generation", "Observed Generation", "mdi:counter"),
]

# Additional diagnostic sensors per resource kind
_KIND_EXTRA_DIAGNOSTIC_SENSORS: dict[str, list[tuple[str, str, str]]] = {
    "GitRepository": [
        ("interval", "Interval", "mdi:timer-outline"),
        ("artifact_revision", "Artifact Revision", "mdi:tag-outline"),
    ],
    "HelmRepository": [
        ("interval", "Interval", "mdi:timer-outline"),
        ("artifact_revision", "Artifact Revision", "mdi:tag-outline"),
    ],
    "HelmChart": [
        ("interval", "Interval", "mdi:timer-outline"),
        ("artifact_revision", "Artifact Revision", "mdi:tag-outline"),
    ],
    "OCIRepository": [
        ("interval", "Interval", "mdi:timer-outline"),
        ("artifact_revision", "Artifact Revision", "mdi:tag-outline"),
    ],
    "Bucket": [
        ("interval", "Interval", "mdi:timer-outline"),
        ("artifact_revision", "Artifact Revision", "mdi:tag-outline"),
    ],
    "HelmRelease": [
        ("interval", "Interval", "mdi:timer-outline"),
        ("last_applied_revision", "Last Applied Revision", "mdi:tag-outline"),
    ],
    "Kustomization": [
        ("interval", "Interval", "mdi:timer-outline"),
        ("last_applied_revision", "Last Applied Revision", "mdi:tag-outline"),
    ],
    "FluxInstance": [
        ("last_applied_revision", "Last Applied Revision", "mdi:tag-outline"),
    ],
    "ResourceSet": [
        ("interval", "Interval", "mdi:timer-outline"),
    ],
    "ArtifactGenerator": [
        ("artifact_count", "Generated Artifacts", "mdi:counter"),
    ],
    "ExternalArtifact": [
        ("artifact_revision", "Artifact Revision", "mdi:tag-outline"),
    ],
    "ResourceSetInputProvider": [],
    "ImageRepository": [
        ("interval", "Interval", "mdi:timer-outline"),
        ("tag_count", "Tag Count", "mdi:counter"),
        ("last_scan_time", "Last Scan", "mdi:clock-outline"),
    ],
    "ImagePolicy": [
        ("latest_tag", "Latest Tag", "mdi:tag-outline"),
    ],
    "ImageUpdateAutomation": [
        ("interval", "Interval", "mdi:timer-outline"),
        ("last_automation_run_time", "Last Run", "mdi:clock-outline"),
        ("last_push_commit", "Last Push Commit", "mdi:source-commit"),
        ("last_push_time", "Last Push Time", "mdi:clock-outline"),
    ],
    "Receiver": [
        ("interval", "Interval", "mdi:timer-outline"),
    ],
    "FluxReport": [
        ("distribution_version", "Flux Version", "mdi:tag-outline"),
        ("operator_version", "Operator Version", "mdi:tag-outline"),
        ("kubernetes_version", "Kubernetes Version", "mdi:kubernetes"),
        ("failing_resources", "Failing Resources", "mdi:alert-circle-outline"),
    ],
    "ControllerComponent": [
        ("desired_replicas", "Desired Replicas", "mdi:counter"),
        ("ready_replicas", "Ready Replicas", "mdi:counter"),
        ("available_replicas", "Available Replicas", "mdi:counter"),
    ],
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up FluxCD sensor entities from a config entry.

    Creates one primary status sensor and several diagnostic sensors for
    each FluxCD resource discovered in the Kubernetes cluster.
    """
    coordinator: FluxCDCoordinator = entry.runtime_data

    sensors: list[SensorEntity] = []
    if coordinator.data:
        for resources in coordinator.data.values():
            for resource in resources:
                sensors.append(FluxCDResourceSensor(coordinator, entry, resource))
                sensors.extend(
                    _create_diagnostic_sensors(coordinator, entry, resource)
                )

    async_add_entities(sensors)

    # Track which unique IDs have already been added as entities
    known_ids: set[str] = {s.unique_id for s in sensors if s.unique_id}
    # Entities queued again after a removal, until Home Assistant registers them
    pending: dict[str, Any] = {}

    # Register a listener to add new entities when resources are discovered
    entry.async_on_unload(
        coordinator.async_add_listener(
            partial(
                _async_check_new_entities,
                coordinator,
                entry,
                async_add_entities,
                known_ids,
                pending,
            )
        )
    )


def _async_check_new_entities(
    coordinator: FluxCDCoordinator,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    known_ids: set[str],
    pending: dict[str, Any] | None = None,
) -> None:
    """Check for new FluxCD resources and add entities for them.

    ``pending`` maps the unique ID of each entity queued again after a removal
    to the registry's deleted record it answered, until Home Assistant has
    registered the entity; a later check then neither queues it twice nor
    misses a second removal (which leaves a new deleted record).
    """
    if pending is None:
        pending = {}
    # Devices removed since the last check (their resource left the cluster,
    # or the user deleted them) took their entities with them: forget those
    # unique IDs so the entities are created again if the resource returns.
    removed = getattr(coordinator, "removed_keys", None)
    if removed:
        for kind, namespace, name in list(removed):
            for uid in _entity_unique_ids(entry.entry_id, kind, namespace, name):
                known_ids.discard(uid)
                pending.pop(uid, None)
        removed.clear()

    if not coordinator.data:
        return

    entity_reg = er.async_get(coordinator.hass) if getattr(coordinator, "hass", None) else None
    new_sensors: list[SensorEntity] = []
    for resources in coordinator.data.values():
        for resource in resources:
            ids = _entity_unique_ids(
                entry.entry_id, resource.kind, resource.namespace, resource.name
            )
            # Each entity on its own: one removed outside this integration's
            # own paths (by the user, or with its device by another path) and
            # still listed is created again, and only that one.
            for uid in ids & known_ids:
                record = _deleted_record(entity_reg, uid)
                if uid in pending:
                    if record is None:
                        if _is_registered(entity_reg, uid):
                            pending.pop(uid)  # registered: no longer waiting
                        continue
                    if record is pending[uid]:
                        continue  # still waiting for Home Assistant to add it
                if record is not None:
                    known_ids.discard(uid)

            missing = ids - known_ids
            if not missing:
                continue
            candidates: list[SensorEntity] = []
            status_id = _build_unique_id(entry.entry_id, resource)
            if status_id in missing:
                candidates.append(FluxCDResourceSensor(coordinator, entry, resource))
            candidates.extend(
                diag
                for diag in _create_diagnostic_sensors(coordinator, entry, resource)
                if diag.unique_id in missing
            )
            for entity in candidates:
                uid = entity.unique_id
                known_ids.add(uid)
                record = _deleted_record(entity_reg, uid)
                if record is not None:
                    pending[uid] = record
                else:
                    pending.pop(uid, None)
                new_sensors.append(entity)

    if new_sensors:
        async_add_entities(new_sensors)


def _is_registered(entity_reg: Any, unique_id: str) -> bool:
    """Return True if the entity registry holds this sensor."""
    if entity_reg is None:
        return False
    return entity_reg.async_get_entity_id("sensor", DOMAIN, unique_id) is not None


def _deleted_record(entity_reg: Any, unique_id: str) -> Any:
    """Return the registry's deleted record if the entity was removed, else None.

    Requires proof: the entity is gone from the registry AND listed among its
    deleted entities (Home Assistant 2024.9 and later keep both), so an entity
    that is still being added is never mistaken for a removed one.
    """
    if entity_reg is None or _is_registered(entity_reg, unique_id):
        return None
    deleted = getattr(entity_reg, "deleted_entities", None) or {}
    return deleted.get(("sensor", DOMAIN, unique_id))


def _entity_unique_ids(entry_id: str, kind: str, namespace: str, name: str) -> set[str]:
    """Return the unique IDs of every entity created for one resource."""
    base = _unique_id_key(entry_id, kind, namespace, name)
    defs = list(_COMMON_DIAGNOSTIC_SENSORS) + _KIND_EXTRA_DIAGNOSTIC_SENSORS.get(kind, [])
    return {base} | {f"{base}_{attr_key}" for attr_key, _name, _icon in defs}


def _unique_id_key(entry_id: str, kind: str, namespace: str, name: str) -> str:
    """Return the raw unique-ID string for a resource (entry_id + kind + ns + name).

    This is the single source of truth for the unique-ID format.  All helpers
    and methods that need to build or match a unique ID must call this function
    instead of constructing the string themselves.
    """
    return f"{DOMAIN}_{entry_id}_{kind}_{namespace}_{name}"


def _device_identifier(
    entry_id: str, kind: str, namespace: str, name: str
) -> frozenset:
    """Return the device-registry identifier set for a FluxCD resource.

    This is the single source of truth for the device-identifier format.  All
    helpers and methods that need to build or match a device identifier must
    call this function instead of constructing the set themselves.
    """
    return frozenset({(DOMAIN, f"{entry_id}_{kind}_{namespace}_{name}")})


def _build_unique_id(entry_id: str, resource: FluxResource) -> str:
    """Build a unique ID for a FluxCD resource sensor.

    The ID encodes the config-entry, resource kind, namespace and name so
    that two resources that share the same namespace/name but have different
    kinds (e.g. a HelmRelease *and* a HelmRepository both called
    "traefik/traefik") always produce distinct unique IDs and are therefore
    registered as separate entities in Home Assistant.
    """
    return _unique_id_key(entry_id, resource.kind, resource.namespace, resource.name)


def _build_device_info(entry_id: str, resource: FluxResource) -> dict[str, Any]:
    """Build device_info for a single FluxCD resource instance.

    Each resource is its own top-level HA device.  There are no intermediate
    kind or category devices — resources appear directly in the integration's
    device list so users can navigate straight to a resource.

    The device name includes both the namespace/name *and* the resource kind
    (e.g. "traefik/traefik (Helm Release)").  This is important because it is
    common for multiple FluxCD resource types to share the same namespace and
    name (e.g. a HelmRelease *and* a HelmRepository both called
    "traefik/traefik").  Without the kind suffix those two devices would have
    identical display names in the HA UI, causing their entities to appear as
    duplicates.

    Resource identifiers include kind, namespace and name so that each
    Kubernetes resource maps to a stable, unique device.  If a resource is
    renamed in the cluster HA will treat it as a new device (the old one
    becomes orphaned), which is the expected behaviour for k8s-backed
    integrations.
    """
    kind = resource.kind
    resource_type = _KIND_TO_RESOURCE_TYPE.get(kind, kind)
    if kind == "ControllerComponent":
        resource_type = "Flux Controller"

    return {
        "identifiers": _device_identifier(entry_id, kind, resource.namespace, resource.name),
        # Include the resource kind in the name so that two resources sharing
        # the same namespace/name but of different kinds (e.g. a HelmRelease
        # *and* a HelmRepository both named "traefik/traefik") appear as
        # clearly distinct devices instead of merging into one in the HA UI.
        "name": f"{resource.namespace}/{resource.name} ({resource_type})",
        "manufacturer": "FluxCD",
        "model": resource_type,
        # No via_device: resource devices are top-level navigation nodes so
        # clicking one goes directly to that resource's entity page.
    }


def _create_diagnostic_sensors(
    coordinator: FluxCDCoordinator,
    entry: ConfigEntry,
    resource: FluxResource,
) -> list[FluxCDDiagnosticSensor]:
    """Create diagnostic sensor entities for a FluxCD resource."""
    defs: list[tuple[str, str, str]] = list(_COMMON_DIAGNOSTIC_SENSORS)
    defs.extend(_KIND_EXTRA_DIAGNOSTIC_SENSORS.get(resource.kind, []))
    return [
        FluxCDDiagnosticSensor(coordinator, entry, resource, attr_key, name, icon)
        for attr_key, name, icon in defs
    ]


class FluxCDResourceSensor(CoordinatorEntity[FluxCDCoordinator], SensorEntity):
    """Sensor entity representing a single FluxCD resource.

    The primary state is the ready status (ready, not_ready, progressing,
    suspended, or unknown).  Extra state attributes expose the most useful
    per-resource fields at a glance.  Detailed diagnostic data is split out
    into separate FluxCDDiagnosticSensor entities so that it appears in the
    "Diagnostic" section of the HA device page.

    Because has_entity_name is True, HA automatically prefixes this entity
    with the device name ("traefik/traefik") in global views while showing
    just "Status" on the device page — matching the Portainer-style layout.
    """

    _attr_has_entity_name = True
    # A fixed list of states: the stored values are the plain state strings
    # (ready, not_ready, ...); the UI shows the translated words from
    # strings.json (entity.sensor.status.state).
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(STATUS_OPTIONS)
    _attr_translation_key = "status"

    def __init__(
        self,
        coordinator: FluxCDCoordinator,
        entry: ConfigEntry,
        resource: FluxResource,
    ) -> None:
        """Initialize the FluxCD resource sensor."""
        super().__init__(
            coordinator,
            context=_build_unique_id(entry.entry_id, resource),
        )

        self._entry_id = entry.entry_id
        self._resource_kind = resource.kind
        self._resource_name = resource.name
        self._resource_namespace = resource.namespace

        self._attr_unique_id = _build_unique_id(entry.entry_id, resource)
        self._attr_name = "Status"
        self._attr_icon = _KIND_ICONS.get(resource.kind, "mdi:kubernetes")
        self._attr_device_info = _build_device_info(entry.entry_id, resource)

    def _find_resource(self) -> FluxResource | None:
        """Find this sensor's resource in the coordinator data."""
        if not self.coordinator.data:
            return None
        resources = self.coordinator.data.get(self._resource_kind, [])
        for res in resources:
            if (
                res.name == self._resource_name
                and res.namespace == self._resource_namespace
            ):
                return res
        return None

    def _lookup_resource(
        self, kind: str, namespace: str, name: str
    ) -> tuple[str | None, str | None]:
        """Look up a FluxCD resource's HA entity ID and device ID.

        Uses the HA entity and device registries to resolve a (kind, namespace,
        name) triple to the entity_id of the target resource's Status sensor and
        the internal HA device ID of its device entry.

        Returns (entity_id, device_id) where either value may be None if the
        target resource has not been registered in HA yet, or if hass is not
        available.
        """
        if self.hass is None:
            return None, None

        target_unique_id = _unique_id_key(self._entry_id, kind, namespace, name)
        entity_reg = er.async_get(self.hass)
        entity_id = entity_reg.async_get_entity_id("sensor", DOMAIN, target_unique_id)

        device_reg = dr.async_get(self.hass)
        device = device_reg.async_get_device(
            identifiers=_device_identifier(self._entry_id, kind, namespace, name)
        )
        device_id = device.id if device else None

        return entity_id, device_id

    def _resolve_relationships(self, resource: FluxResource) -> dict[str, Any]:
        """Resolve source/chart refs to HA entity and device IDs.

        For resources that carry normalized source_ref_* or chart_ref_* fields
        (Kustomization, HelmChart, HelmRelease, ResourceSet, …) we look up the
        referenced resource in the HA entity/device registries and expose the
        resolved IDs as attributes.  This allows dashboards and automations to
        navigate directly to the linked resource entity.

        When a namespace is not specified in the ref we fall back to the
        referencing resource's own namespace, matching Flux's defaulting
        behaviour.
        """
        result: dict[str, Any] = {}
        extra = resource.extra_attributes

        # --- source ref (all relevant resource types) ---
        source_kind = extra.get("source_ref_kind", "")
        source_name = extra.get("source_ref_name", "")
        # Flux defaults the sourceRef namespace to the resource's own namespace
        source_ns = extra.get("source_ref_namespace") or resource.namespace

        if source_kind and source_name:
            entity_id, device_id = self._lookup_resource(
                source_kind, source_ns, source_name
            )
            if entity_id:
                result["source_entity_id"] = entity_id
            if device_id:
                result["source_device_id"] = device_id

        # --- chart ref (HelmRelease spec.chartRef: OCIRepository, HelmChart
        #     or ExternalArtifact) ---
        chart_ref_kind = extra.get("chart_ref_kind", "")
        chart_ref_name = extra.get("chart_ref_name", "")
        chart_ref_ns = extra.get("chart_ref_namespace") or resource.namespace

        if chart_ref_kind and chart_ref_name:
            entity_id, device_id = self._lookup_resource(
                chart_ref_kind, chart_ref_ns, chart_ref_name
            )
            if entity_id:
                result["chart_entity_id"] = entity_id
            if device_id:
                result["chart_device_id"] = device_id

        return result

    @property
    def native_value(self) -> str | None:
        """Return the ready status of the FluxCD resource.

        None (shown by Home Assistant as `unknown`) when the resource is not
        in the latest data or its status is unknown: an enum sensor may only
        report one of its options.
        """
        resource = self._find_resource()
        if resource is None or resource.ready_status not in STATUS_OPTIONS:
            return None
        return resource.ready_status

    @property
    def available(self) -> bool:
        """Return True if the coordinator has data."""
        return self.coordinator.last_update_success

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return primary state attributes for the FluxCD resource."""
        resource = self._find_resource()
        if resource is None:
            return {}

        attrs: dict[str, Any] = {
            "category": resource.category.lower(),
            "kind": resource.kind,
            "namespace": resource.namespace,
            "resource_name": resource.name,
            "suspended": resource.suspend,
            "reason": resource.reason,
            "message": resource.message,
            # When the Ready condition (Available for controllers) last changed
            "ready_changed_at": resource.reconcile_time,
            # Deprecated alias of ready_changed_at (same value; it was never
            # the time of the last reconcile); to be removed in a later release
            "reconcile_time": resource.reconcile_time,
        }

        # Add kind-specific primary attributes (source, chart, version, summary, …)
        attrs.update(resource.extra_attributes)

        # Add resolved entity/device relationships for source and chart refs
        attrs.update(self._resolve_relationships(resource))

        # Remove empty-string and None values to avoid UI noise
        return {k: v for k, v in attrs.items() if v is not None and v != ""}


class FluxCDDiagnosticSensor(CoordinatorEntity[FluxCDCoordinator], SensorEntity):
    """Diagnostic sensor exposing a single low-level attribute of a FluxCD resource.

    These sensors appear under the "Diagnostic" section of the HA device page,
    keeping the primary sensor uncluttered while still surfacing useful data.

    Because has_entity_name is True, HA prefixes the entity with the device
    name in global views (e.g. "traefik/traefik Ready Condition") while
    showing just "Ready Condition" on the device page.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: FluxCDCoordinator,
        entry: ConfigEntry,
        resource: FluxResource,
        attr_key: str,
        display_name: str,
        icon: str,
    ) -> None:
        """Initialize the diagnostic sensor."""
        resource_unique_id = _build_unique_id(entry.entry_id, resource)
        super().__init__(coordinator, context=resource_unique_id)

        self._resource_kind = resource.kind
        self._resource_name = resource.name
        self._resource_namespace = resource.namespace
        self._attr_key = attr_key

        self._attr_unique_id = f"{resource_unique_id}_{attr_key}"
        self._attr_name = display_name
        self._attr_icon = icon
        self._attr_device_info = _build_device_info(entry.entry_id, resource)

    def _find_resource(self) -> FluxResource | None:
        """Find this sensor's resource in the coordinator data."""
        if not self.coordinator.data:
            return None
        resources = self.coordinator.data.get(self._resource_kind, [])
        for res in resources:
            if (
                res.name == self._resource_name
                and res.namespace == self._resource_namespace
            ):
                return res
        return None

    @property
    def native_value(self) -> Any:
        """Return the value of the diagnostic attribute."""
        resource = self._find_resource()
        if resource is None:
            return None

        # Special-cased fields that live on the model or are derived from conditions
        if self._attr_key == "observed_generation":
            return resource.observed_generation
        if self._attr_key == "ready_condition":
            return _get_condition_flag(resource.conditions, "Ready")
        if self._attr_key == "artifact_in_storage":
            return _get_condition_flag(resource.conditions, "ArtifactInStorage")

        # Controller replica counts are stored in extra_attributes
        if self._attr_key in ("desired_replicas", "ready_replicas", "available_replicas"):
            return resource.extra_attributes.get(self._attr_key)

        # All other diagnostic attributes come from the diagnostic_attributes dict
        return resource.diagnostic_attributes.get(self._attr_key)

    @property
    def available(self) -> bool:
        """Return True if the coordinator has data."""
        return self.coordinator.last_update_success
