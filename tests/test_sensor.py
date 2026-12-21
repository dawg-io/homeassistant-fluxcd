"""Tests for FluxCD sensor helper functions.

Covers _build_unique_id and _build_device_info which are the core functions
responsible for ensuring each FluxCD entity/device is uniquely identified in
Home Assistant.
"""

from __future__ import annotations

# conftest.py loads sensor.py via stubs so we can import the pure helpers.
from fluxcd_k8s.const import DOMAIN
from fluxcd_k8s.models import parse_flux_resource
from fluxcd_k8s.sensor import FluxCDResourceSensor, _build_device_info, _build_unique_id


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_resource(kind: str, name: str, namespace: str = "default"):
    """Return a minimal FluxResource for the given kind/name/namespace."""
    raw = {
        "metadata": {"name": name, "namespace": namespace},
        "spec": {},
        "status": {},
    }
    return parse_flux_resource(raw, kind)


ENTRY_ID = "test_entry_abc123"


# ---------------------------------------------------------------------------
# _build_unique_id
# ---------------------------------------------------------------------------

class TestBuildUniqueId:
    def test_includes_domain_prefix(self):
        """unique_id must start with the integration DOMAIN."""
        resource = _make_resource("HelmRelease", "traefik", "traefik")
        uid = _build_unique_id(ENTRY_ID, resource)
        assert uid.startswith(f"{DOMAIN}_"), (
            f"unique_id '{uid}' should start with '{DOMAIN}_'"
        )

    def test_includes_entry_id(self):
        resource = _make_resource("HelmRelease", "traefik", "traefik")
        uid = _build_unique_id(ENTRY_ID, resource)
        assert ENTRY_ID in uid

    def test_includes_kind(self):
        resource = _make_resource("HelmRelease", "traefik", "traefik")
        uid = _build_unique_id(ENTRY_ID, resource)
        assert "HelmRelease" in uid

    def test_includes_namespace_and_name(self):
        resource = _make_resource("Kustomization", "my-app", "my-ns")
        uid = _build_unique_id(ENTRY_ID, resource)
        assert "my-app" in uid
        assert "my-ns" in uid

    def test_different_kinds_same_namespace_name_produce_different_ids(self):
        """Core requirement: same namespace/name under different kinds must
        never share a unique_id, otherwise HA would treat them as the same
        entity and silently drop one."""
        helm_release = _make_resource("HelmRelease", "traefik", "traefik")
        helm_repo = _make_resource("HelmRepository", "traefik", "traefik")

        uid_hr = _build_unique_id(ENTRY_ID, helm_release)
        uid_repo = _build_unique_id(ENTRY_ID, helm_repo)

        assert uid_hr != uid_repo, (
            "HelmRelease and HelmRepository with same name must have different unique_ids"
        )

    def test_different_namespaces_produce_different_ids(self):
        r1 = _make_resource("Kustomization", "app", "ns-a")
        r2 = _make_resource("Kustomization", "app", "ns-b")
        assert _build_unique_id(ENTRY_ID, r1) != _build_unique_id(ENTRY_ID, r2)

    def test_different_entry_ids_produce_different_ids(self):
        resource = _make_resource("GitRepository", "flux-system", "flux-system")
        uid1 = _build_unique_id("entry-1", resource)
        uid2 = _build_unique_id("entry-2", resource)
        assert uid1 != uid2


# ---------------------------------------------------------------------------
# _build_device_info
# ---------------------------------------------------------------------------

class TestBuildDeviceInfo:
    def test_device_name_includes_namespace_and_name(self):
        resource = _make_resource("HelmRelease", "traefik", "traefik")
        info = _build_device_info(ENTRY_ID, resource)
        assert "traefik/traefik" in info["name"]

    def test_device_name_includes_resource_kind(self):
        """Device name must contain the human-readable resource kind so that
        two resources sharing the same namespace/name but of different kinds
        appear as distinct devices in the HA UI."""
        resource = _make_resource("HelmRelease", "traefik", "traefik")
        info = _build_device_info(ENTRY_ID, resource)
        # The resource_type for HelmRelease is "Helm Releases"
        assert "Helm Releases" in info["name"], (
            f"Device name '{info['name']}' should include the resource type"
        )

    def test_different_kinds_same_namespace_name_produce_different_device_names(self):
        """Core requirement: same namespace/name under different kinds must
        yield distinct device *names* so the HA UI can tell them apart."""
        helm_release = _make_resource("HelmRelease", "traefik", "traefik")
        helm_repo = _make_resource("HelmRepository", "traefik", "traefik")

        name_hr = _build_device_info(ENTRY_ID, helm_release)["name"]
        name_repo = _build_device_info(ENTRY_ID, helm_repo)["name"]

        assert name_hr != name_repo, (
            "Devices for HelmRelease and HelmRepository with the same "
            "namespace/name must have different display names"
        )

    def test_device_identifiers_differ_for_different_kinds(self):
        """Device identifiers (used by HA internally) must differ when kinds
        differ, even if namespace and name are the same."""
        r1 = _make_resource("HelmRelease", "app", "ns")
        r2 = _make_resource("HelmRepository", "app", "ns")

        ids1 = _build_device_info(ENTRY_ID, r1)["identifiers"]
        ids2 = _build_device_info(ENTRY_ID, r2)["identifiers"]
        assert ids1 != ids2

    def test_manufacturer_is_fluxcd(self):
        resource = _make_resource("GitRepository", "repo", "flux-system")
        info = _build_device_info(ENTRY_ID, resource)
        assert info["manufacturer"] == "FluxCD"

    def test_model_matches_resource_type(self):
        resource = _make_resource("Kustomization", "app", "default")
        info = _build_device_info(ENTRY_ID, resource)
        assert info["model"] == "Kustomizations"

    def test_controller_component_label(self):
        """ControllerComponent devices should say 'Flux Controller'."""
        resource = _make_resource("ControllerComponent", "source-controller", "flux-system")
        info = _build_device_info(ENTRY_ID, resource)
        assert "Flux Controller" in info["name"]
        assert info["model"] == "Flux Controller"


# ---------------------------------------------------------------------------
# FluxCDResourceSensor._resolve_relationships
# ---------------------------------------------------------------------------

class _FakeCoordinator:
    """Minimal coordinator stub for instantiating FluxCDResourceSensor."""
    last_update_success = True
    data = {}

    def async_add_listener(self, *args, **kwargs):
        return lambda: None


class _FakeEntry:
    entry_id = ENTRY_ID


class _FakeEntityReg:
    """Entity registry that returns a pre-configured mapping."""
    def __init__(self, mapping: dict[str, str]):
        self._mapping = mapping

    def async_get_entity_id(self, platform, domain, unique_id):
        return self._mapping.get(unique_id)


class _FakeDevice:
    def __init__(self, device_id: str):
        self.id = device_id


class _FakeDeviceReg:
    """Device registry that returns a pre-configured mapping by identifier."""
    def __init__(self, mapping: dict[frozenset, str]):
        self._mapping = mapping

    def async_get_device(self, identifiers):
        device_id = self._mapping.get(identifiers)
        return _FakeDevice(device_id) if device_id else None


def _make_sensor(resource) -> FluxCDResourceSensor:
    """Instantiate a FluxCDResourceSensor with stub coordinator and entry."""
    coordinator = _FakeCoordinator()
    coordinator.data = {resource.kind: [resource]}
    entry = _FakeEntry()
    sensor = FluxCDResourceSensor(coordinator, entry, resource)
    # hass is normally set by HA when the entity is added; use a sentinel so
    # that the self.hass is None guard in _lookup_resource does not short-
    # circuit.  The fake registry lambdas accept and ignore the hass value.
    sensor.hass = object()
    return sensor


class TestResolveRelationships:
    """Tests for _resolve_relationships which resolves source/chart refs to
    HA entity/device IDs using the entity and device registries.
    """

    def _make_kustomization_with_source_ref(
        self,
        source_kind: str = "GitRepository",
        source_name: str = "my-repo",
        source_namespace: str = "flux-system",
    ):
        raw = {
            "metadata": {"name": "apps", "namespace": "flux-system"},
            "spec": {
                "sourceRef": {
                    "kind": source_kind,
                    "name": source_name,
                    "namespace": source_namespace,
                },
                "path": "./apps",
            },
            "status": {},
        }
        return parse_flux_resource(raw, "Kustomization", "Deployments")

    def test_resolves_source_entity_id(self):
        """When the referenced source entity exists, source_entity_id is set."""
        resource = self._make_kustomization_with_source_ref()
        sensor = _make_sensor(resource)

        target_uid = f"{DOMAIN}_{ENTRY_ID}_GitRepository_flux-system_my-repo"

        # Patch the registry helpers used inside _lookup_resource
        import fluxcd_k8s.sensor as sensor_mod
        orig_er = sensor_mod.er
        orig_dr = sensor_mod.dr

        try:
            sensor_mod.er = type("er", (), {
                "async_get": staticmethod(lambda hass: _FakeEntityReg({target_uid: "sensor.my_repo_status"}))
            })()
            sensor_mod.dr = type("dr", (), {
                "async_get": staticmethod(lambda hass: _FakeDeviceReg({}))
            })()
            result = sensor._resolve_relationships(resource)
        finally:
            sensor_mod.er = orig_er
            sensor_mod.dr = orig_dr

        assert result["source_entity_id"] == "sensor.my_repo_status"

    def test_resolves_source_device_id(self):
        """When the referenced source device exists, source_device_id is set."""
        resource = self._make_kustomization_with_source_ref()
        sensor = _make_sensor(resource)

        device_idf = frozenset({(DOMAIN, f"{ENTRY_ID}_GitRepository_flux-system_my-repo")})

        import fluxcd_k8s.sensor as sensor_mod
        orig_er = sensor_mod.er
        orig_dr = sensor_mod.dr

        try:
            sensor_mod.er = type("er", (), {
                "async_get": staticmethod(lambda hass: _FakeEntityReg({}))
            })()
            sensor_mod.dr = type("dr", (), {
                "async_get": staticmethod(lambda hass: _FakeDeviceReg({device_idf: "device-abc"}))
            })()
            result = sensor._resolve_relationships(resource)
        finally:
            sensor_mod.er = orig_er
            sensor_mod.dr = orig_dr

        assert result["source_device_id"] == "device-abc"

    def test_no_relationship_when_hass_is_none(self):
        """When hass is not yet set (entity added before hass is available),
        _lookup_resource must return (None, None) safely without crashing."""
        resource = self._make_kustomization_with_source_ref()
        sensor = _make_sensor(resource)
        sensor.hass = None  # simulate entity accessed before hass is available
        result = sensor._resolve_relationships(resource)
        assert "source_entity_id" not in result
        assert "source_device_id" not in result

    def test_no_relationship_when_resource_absent(self):
        """When the referenced resource is not registered, no rel attrs are added."""
        resource = self._make_kustomization_with_source_ref()
        sensor = _make_sensor(resource)

        import fluxcd_k8s.sensor as sensor_mod
        orig_er = sensor_mod.er
        orig_dr = sensor_mod.dr

        try:
            sensor_mod.er = type("er", (), {
                "async_get": staticmethod(lambda hass: _FakeEntityReg({}))
            })()
            sensor_mod.dr = type("dr", (), {
                "async_get": staticmethod(lambda hass: _FakeDeviceReg({}))
            })()
            result = sensor._resolve_relationships(resource)
        finally:
            sensor_mod.er = orig_er
            sensor_mod.dr = orig_dr

        assert "source_entity_id" not in result
        assert "source_device_id" not in result

    def test_no_relationship_when_no_source_ref(self):
        """Resources without source_ref_kind produce no relationship attrs."""
        resource = _make_resource("GitRepository", "my-repo", "flux-system")
        sensor = _make_sensor(resource)
        result = sensor._resolve_relationships(resource)
        assert result == {}

    def test_namespace_fallback_uses_resource_namespace(self):
        """When source_ref_namespace is empty, the resource's namespace is used."""
        raw = {
            "metadata": {"name": "apps", "namespace": "my-ns"},
            "spec": {
                "sourceRef": {
                    "kind": "GitRepository",
                    "name": "my-repo",
                    # no namespace field — should default to "my-ns"
                },
            },
            "status": {},
        }
        resource = parse_flux_resource(raw, "Kustomization", "Deployments")
        sensor = _make_sensor(resource)

        # The lookup should use "my-ns" (resource namespace) not "" (empty ref ns)
        expected_uid = f"{DOMAIN}_{ENTRY_ID}_GitRepository_my-ns_my-repo"

        import fluxcd_k8s.sensor as sensor_mod
        orig_er = sensor_mod.er
        orig_dr = sensor_mod.dr

        captured_uids: list[str] = []

        class _FakeCapturingEntityReg:
            def async_get_entity_id(self, platform, domain, unique_id):
                captured_uids.append(unique_id)
                return None

        try:
            sensor_mod.er = type("er", (), {
                "async_get": staticmethod(lambda hass: _FakeCapturingEntityReg())
            })()
            sensor_mod.dr = type("dr", (), {
                "async_get": staticmethod(lambda hass: _FakeDeviceReg({}))
            })()
            sensor._resolve_relationships(resource)
        finally:
            sensor_mod.er = orig_er
            sensor_mod.dr = orig_dr

        assert expected_uid in captured_uids

    def test_helm_release_chart_ref_resolved(self):
        """HelmRelease with chartRef should populate chart_entity_id."""
        raw = {
            "metadata": {"name": "my-release", "namespace": "default"},
            "spec": {
                "interval": "5m",
                "chartRef": {
                    "kind": "HelmChart",
                    "name": "my-helmchart",
                    "namespace": "flux-system",
                },
            },
            "status": {},
        }
        resource = parse_flux_resource(raw, "HelmRelease", "Deployments")
        sensor = _make_sensor(resource)

        chart_uid = f"{DOMAIN}_{ENTRY_ID}_HelmChart_flux-system_my-helmchart"

        import fluxcd_k8s.sensor as sensor_mod
        orig_er = sensor_mod.er
        orig_dr = sensor_mod.dr

        try:
            sensor_mod.er = type("er", (), {
                "async_get": staticmethod(lambda hass: _FakeEntityReg({chart_uid: "sensor.my_helmchart_status"}))
            })()
            sensor_mod.dr = type("dr", (), {
                "async_get": staticmethod(lambda hass: _FakeDeviceReg({}))
            })()
            result = sensor._resolve_relationships(resource)
        finally:
            sensor_mod.er = orig_er
            sensor_mod.dr = orig_dr

        assert result["chart_entity_id"] == "sensor.my_helmchart_status"


# ---------------------------------------------------------------------------
# Diagnostic sensor definitions
# ---------------------------------------------------------------------------

def _diagnostic_keys(kind: str) -> list[str]:
    import fluxcd_k8s.sensor as sensor_mod

    resource = _make_resource(kind, "thing", "flux-system")
    coordinator = _FakeCoordinator()
    coordinator.data = {kind: [resource]}
    sensors = sensor_mod._create_diagnostic_sensors(coordinator, _FakeEntry(), resource)
    return [s._attr_key for s in sensors]


class TestDiagnosticSensorDefinitions:
    def test_external_artifact_has_no_interval(self):
        """ExternalArtifact has no spec.interval; only the artifact revision."""
        assert _diagnostic_keys("ExternalArtifact") == [
            "ready_condition",
            "observed_generation",
            "artifact_revision",
        ]

    def test_artifact_generator_reports_generated_artifacts(self):
        assert _diagnostic_keys("ArtifactGenerator") == [
            "ready_condition",
            "observed_generation",
            "artifact_count",
        ]

    def test_existing_kinds_keep_their_sensor_keys(self):
        """Unique IDs are built from these keys, so they must not change."""
        assert _diagnostic_keys("HelmRelease") == [
            "ready_condition",
            "observed_generation",
            "interval",
            "last_applied_revision",
        ]
        assert _diagnostic_keys("ResourceSet") == [
            "ready_condition",
            "observed_generation",
            "interval",
        ]
        assert _diagnostic_keys("OCIRepository") == [
            "ready_condition",
            "observed_generation",
            "interval",
            "artifact_revision",
        ]

    def test_artifact_generator_count_is_the_sensor_value(self):
        import fluxcd_k8s.sensor as sensor_mod

        raw = {
            "metadata": {"name": "split", "namespace": "flux-system"},
            "spec": {},
            "status": {
                "inventory": [
                    {"kind": "ExternalArtifact", "name": "a"},
                    {"kind": "Namespace", "name": "team-a"},
                ]
            },
        }
        resource = parse_flux_resource(raw, "ArtifactGenerator")
        coordinator = _FakeCoordinator()
        coordinator.data = {"ArtifactGenerator": [resource]}
        sensors = sensor_mod._create_diagnostic_sensors(coordinator, _FakeEntry(), resource)
        by_key = {s._attr_key: s for s in sensors}
        assert by_key["artifact_count"].native_value == 1


# ---------------------------------------------------------------------------
# Automation kinds and FluxReport
# ---------------------------------------------------------------------------

class TestNewKindDiagnosticSensors:
    def test_image_repository(self):
        assert _diagnostic_keys("ImageRepository") == [
            "ready_condition",
            "observed_generation",
            "interval",
            "tag_count",
            "last_scan_time",
        ]

    def test_image_policy(self):
        assert _diagnostic_keys("ImagePolicy") == [
            "ready_condition",
            "observed_generation",
            "latest_tag",
        ]

    def test_image_update_automation(self):
        assert _diagnostic_keys("ImageUpdateAutomation") == [
            "ready_condition",
            "observed_generation",
            "interval",
            "last_automation_run_time",
            "last_push_commit",
            "last_push_time",
        ]

    def test_receiver(self):
        assert _diagnostic_keys("Receiver") == [
            "ready_condition",
            "observed_generation",
            "interval",
        ]

    def test_flux_report(self):
        assert _diagnostic_keys("FluxReport") == [
            "ready_condition",
            "observed_generation",
            "distribution_version",
            "operator_version",
            "kubernetes_version",
            "failing_resources",
        ]

    def test_values_come_from_the_parsed_resource(self):
        import fluxcd_k8s.sensor as sensor_mod

        raw = {
            "metadata": {"name": "podinfo", "namespace": "flux-system"},
            "spec": {"image": "nginx", "interval": "5m"},
            "status": {"lastScanResult": {"tagCount": 7, "scanTime": "2026-12-20T10:00:00Z"}},
        }
        resource = parse_flux_resource(raw, "ImageRepository", "Automation")
        coordinator = _FakeCoordinator()
        coordinator.data = {"ImageRepository": [resource]}
        sensors = sensor_mod._create_diagnostic_sensors(coordinator, _FakeEntry(), resource)
        by_key = {s._attr_key: s.native_value for s in sensors}
        assert by_key["tag_count"] == 7
        assert by_key["interval"] == "5m"
        assert by_key["last_scan_time"] == "2026-12-20T10:00:00Z"

    def test_device_names(self):
        for kind, label in (
            ("ImageRepository", "Image Repositories"),
            ("ImagePolicy", "Image Policies"),
            ("ImageUpdateAutomation", "Image Update Automations"),
            ("Receiver", "Receivers"),
            ("FluxReport", "Flux Reports"),
        ):
            info = _build_device_info(ENTRY_ID, _make_resource(kind, "x", "flux-system"))
            assert info["name"] == f"flux-system/x ({label})"
            assert info["model"] == label

    def test_new_kinds_have_icons(self):
        import fluxcd_k8s.sensor as sensor_mod

        for kind in ("ImageRepository", "ImagePolicy", "ImageUpdateAutomation", "Receiver", "FluxReport"):
            assert kind in sensor_mod._KIND_ICONS


def _resolve_with(resource, entity_map):
    """Run _resolve_relationships with a fake entity registry."""
    import fluxcd_k8s.sensor as sensor_mod

    sensor = _make_sensor(resource)
    orig_er, orig_dr = sensor_mod.er, sensor_mod.dr
    try:
        sensor_mod.er = type("er", (), {
            "async_get": staticmethod(lambda hass: _FakeEntityReg(entity_map))
        })()
        sensor_mod.dr = type("dr", (), {
            "async_get": staticmethod(lambda hass: _FakeDeviceReg({}))
        })()
        return sensor._resolve_relationships(resource)
    finally:
        sensor_mod.er, sensor_mod.dr = orig_er, orig_dr


class TestNewKindRelationships:
    def _policy(self, repo_ref):
        raw = {
            "metadata": {"name": "podinfo", "namespace": "apps"},
            "spec": {"imageRepositoryRef": repo_ref},
            "status": {},
        }
        return parse_flux_resource(raw, "ImagePolicy", "Automation")

    def _automation(self, source_ref):
        raw = {
            "metadata": {"name": "apps", "namespace": "flux-system"},
            "spec": {"sourceRef": source_ref},
            "status": {},
        }
        return parse_flux_resource(raw, "ImageUpdateAutomation", "Automation")

    def test_image_policy_links_repository_in_its_own_namespace(self):
        uid = f"{DOMAIN}_{ENTRY_ID}_ImageRepository_apps_podinfo"
        result = _resolve_with(self._policy({"name": "podinfo"}), {uid: "sensor.repo"})
        assert result["source_entity_id"] == "sensor.repo"

    def test_image_policy_links_repository_in_another_namespace(self):
        uid = f"{DOMAIN}_{ENTRY_ID}_ImageRepository_images_podinfo"
        result = _resolve_with(
            self._policy({"name": "podinfo", "namespace": "images"}), {uid: "sensor.repo"}
        )
        assert result["source_entity_id"] == "sensor.repo"

    def test_image_policy_untracked_repository_leaves_ids_out(self):
        result = _resolve_with(self._policy({"name": "podinfo"}), {})
        assert result == {}

    def test_automation_links_git_repository(self):
        uid = f"{DOMAIN}_{ENTRY_ID}_GitRepository_flux-system_fleet"
        result = _resolve_with(self._automation({"name": "fleet"}), {uid: "sensor.fleet"})
        assert result["source_entity_id"] == "sensor.fleet"

    def test_automation_links_git_repository_in_another_namespace(self):
        uid = f"{DOMAIN}_{ENTRY_ID}_GitRepository_git_fleet"
        result = _resolve_with(
            self._automation({"kind": "GitRepository", "name": "fleet", "namespace": "git"}),
            {uid: "sensor.fleet"},
        )
        assert result["source_entity_id"] == "sensor.fleet"

    def test_automation_untracked_source_leaves_ids_out(self):
        assert _resolve_with(self._automation({"name": "fleet"}), {}) == {}


class TestFluxReportStatusAttributes:
    def test_disabled_report_shows_suspended(self):
        raw = {
            "metadata": {
                "name": "flux",
                "namespace": "flux-system",
                "annotations": {"fluxcd.controlplane.io/reconcile": "disabled"},
            },
            "spec": {},
            "status": {},
        }
        resource = parse_flux_resource(raw, "FluxReport", "Controllers")
        sensor = _make_sensor(resource)
        sensor.hass = None
        attrs = sensor.extra_state_attributes
        assert sensor.native_value == "suspended"
        assert attrs["suspended"] is True
        assert attrs["category"] == "controllers"


class TestSetupEntryUsesRuntimeData:
    """The sensor platform reads the coordinator from entry.runtime_data."""

    def test_entities_come_from_runtime_data(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        from fluxcd_k8s import sensor

        resource = _make_resource("GitRepository", "flux-system", "flux-system")
        coordinator = SimpleNamespace(
            data={"GitRepository": [resource]},
            async_add_listener=MagicMock(return_value=lambda: None),
        )
        entry = SimpleNamespace(
            entry_id="e1", runtime_data=coordinator, async_on_unload=MagicMock()
        )
        hass = SimpleNamespace(data={})  # nothing in hass.data
        added = []
        # The SensorEntity stub has no unique_id property; HA's returns _attr_unique_id
        uid = property(lambda self: self._attr_unique_id)
        with (
            patch.object(sensor.FluxCDResourceSensor, "unique_id", uid, create=True),
            patch.object(sensor.FluxCDDiagnosticSensor, "unique_id", uid, create=True),
        ):
            asyncio.run(sensor.async_setup_entry(hass, entry, added.extend))
        unique_ids = {e._attr_unique_id for e in added}
        assert _build_unique_id("e1", resource) in unique_ids
        entry.async_on_unload.assert_called_once()


class TestRemovedResourcesAreForgotten:
    """After a device is removed, its entities are created again if the resource returns."""

    def test_removed_keys_clear_known_ids(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        from fluxcd_k8s import sensor

        resource = _make_resource("Kustomization", "web", "apps")
        entry = SimpleNamespace(entry_id="e1")
        coordinator = SimpleNamespace(data={"Kustomization": [resource]}, removed_keys=set())
        known: set[str] = set()
        added: list = []
        uid = property(lambda self: self._attr_unique_id)
        with (
            patch.object(sensor.FluxCDResourceSensor, "unique_id", uid, create=True),
            patch.object(sensor.FluxCDDiagnosticSensor, "unique_id", uid, create=True),
        ):
            sensor._async_check_new_entities(coordinator, entry, added.extend, known)
            first = {e._attr_unique_id for e in added}
            assert first == sensor._entity_unique_ids("e1", "Kustomization", "apps", "web")

            # Polled again: nothing new
            added.clear()
            sensor._async_check_new_entities(coordinator, entry, added.extend, known)
            assert added == []

            # Device removed, resource back on the next poll: all entities again
            coordinator.removed_keys.add(("Kustomization", "apps", "web"))
            sensor._async_check_new_entities(coordinator, entry, added.extend, known)
            assert {e._attr_unique_id for e in added} == first
            assert coordinator.removed_keys == set()


class TestReAddAfterRegistryRemoval:
    """Entities removed outside this integration's own paths come back too."""

    class _Registry:
        def __init__(self, registered=(), deleted=()):
            self.registered = set(registered)
            self.deleted_entities = {("sensor", DOMAIN, uid): object() for uid in deleted}

        def async_get_entity_id(self, platform, domain, unique_id):
            return f"sensor.{unique_id}" if unique_id in self.registered else None

    def _run(self, registry, checks=1, pending=None, between=None):
        """Run the check ``checks`` times; return the IDs and what each run added."""
        from types import SimpleNamespace
        from unittest.mock import patch

        from fluxcd_k8s import sensor

        resource = _make_resource("Kustomization", "web", "apps")
        entry = SimpleNamespace(entry_id="e1")
        coordinator = SimpleNamespace(
            data={"Kustomization": [resource]}, removed_keys=set(), hass=object()
        )
        ids = sensor._entity_unique_ids("e1", "Kustomization", "apps", "web")
        known = set(ids)
        pending = {} if pending is None else pending
        runs: list[set[str]] = []
        uid = property(lambda self: self._attr_unique_id)
        with (
            patch.object(sensor.FluxCDResourceSensor, "unique_id", uid, create=True),
            patch.object(sensor.FluxCDDiagnosticSensor, "unique_id", uid, create=True),
            patch.object(sensor.er, "async_get", return_value=registry),
        ):
            for n in range(checks):
                added: list = []
                sensor._async_check_new_entities(
                    coordinator, entry, added.extend, known, pending
                )
                runs.append({e._attr_unique_id for e in added})
                if between:
                    between(n, registry)
        if checks == 1:
            return ids, runs[0]
        return ids, runs

    def test_deleted_entities_are_created_again(self):
        from fluxcd_k8s import sensor

        ids = sensor._entity_unique_ids("e1", "Kustomization", "apps", "web")
        _, added = self._run(self._Registry(deleted=ids))
        assert added == ids

    def test_registered_entity_is_left_alone(self):
        status = _build_unique_id("e1", _make_resource("Kustomization", "web", "apps"))
        _, added = self._run(self._Registry(registered=[status], deleted=[status]))
        assert added == set()

    def test_entity_still_being_added_is_not_duplicated(self):
        """Not in the registry yet, and not deleted either: no second copy."""
        _, added = self._run(self._Registry())
        assert added == set()

    def test_only_the_deleted_entity_is_created_again(self):
        """Status deleted, diagnostics still registered: only the status comes back."""
        status = _build_unique_id("e1", _make_resource("Kustomization", "web", "apps"))
        from fluxcd_k8s import sensor

        ids = sensor._entity_unique_ids("e1", "Kustomization", "apps", "web")
        registry = self._Registry(registered=ids - {status}, deleted=[status])
        _, added = self._run(registry)
        assert added == {status}

    def test_deleted_diagnostic_alone_is_created_again(self):
        from fluxcd_k8s import sensor

        ids = sensor._entity_unique_ids("e1", "Kustomization", "apps", "web")
        diag = sorted(ids - {_build_unique_id("e1", _make_resource("Kustomization", "web", "apps"))})[0]
        _, added = self._run(self._Registry(registered=ids - {diag}, deleted=[diag]))
        assert added == {diag}

    def test_queued_entity_is_not_queued_twice(self):
        """The deleted record stays until Home Assistant registers it: one copy only."""
        status = _build_unique_id("e1", _make_resource("Kustomization", "web", "apps"))
        _, runs = self._run(self._Registry(deleted=[status]), checks=3)
        assert runs == [{status}, set(), set()]

    def test_registered_then_deleted_again_comes_back(self):
        """Once registered the wait ends; a second removal is seen again."""
        status = _build_unique_id("e1", _make_resource("Kustomization", "web", "apps"))
        pending: dict = {}

        def between(n, registry):
            if n == 0:  # Home Assistant registers the queued entities
                registry.registered |= {u for u in pending}
                registry.deleted_entities.clear()
            elif n == 1:  # the user deletes the status entity again
                registry.registered.discard(status)
                registry.deleted_entities[("sensor", DOMAIN, status)] = object()

        _, runs = self._run(
            self._Registry(deleted=[status]), checks=3, pending=pending, between=between
        )
        assert runs == [{status}, set(), {status}]

    def test_deleted_again_before_registry_seen_comes_back(self):
        """Registered and deleted again between two checks: a new record, so re-add."""
        status = _build_unique_id("e1", _make_resource("Kustomization", "web", "apps"))

        def between(n, registry):
            if n == 0:
                registry.deleted_entities[("sensor", DOMAIN, status)] = object()

        _, runs = self._run(self._Registry(deleted=[status]), checks=2, between=between)
        assert runs == [{status}, {status}]


class TestEnumStatus:
    """The Status sensor is an enum sensor; its state values did not change."""

    def _sensor(self, resource, data=None):
        from types import SimpleNamespace

        coordinator = SimpleNamespace(data=data if data is not None else {resource.kind: [resource]})
        entry = SimpleNamespace(entry_id=ENTRY_ID)
        return FluxCDResourceSensor(coordinator, entry, resource)

    def test_enum_device_class_and_options(self):
        from fluxcd_k8s import const

        sensor = self._sensor(_make_resource("Kustomization", "web"))
        assert sensor._attr_device_class == "enum"
        assert sensor._attr_options == ["ready", "not_ready", "progressing", "suspended", "degraded"]
        assert sensor._attr_translation_key == "status"
        assert sensor._attr_name == "Status"  # entity names unchanged
        states = {v for k, v in vars(const).items() if k.startswith("STATE_")}
        assert states - set(sensor._attr_options) == {"unknown"}

    def test_unknown_is_no_value(self):
        res = _make_resource("Kustomization", "web")  # no conditions -> unknown
        assert res.ready_status == "unknown"
        assert self._sensor(res).native_value is None

    def test_missing_resource_is_no_value(self):
        res = _make_resource("Kustomization", "web")
        assert self._sensor(res, data={}).native_value is None

    def test_state_values_unchanged(self):
        raw = {
            "metadata": {"name": "web", "namespace": "default"},
            "spec": {},
            "status": {"conditions": [{"type": "Ready", "status": "False"}]},
        }
        res = parse_flux_resource(raw, "Kustomization")
        assert self._sensor(res).native_value == "not_ready"

    def test_translations_cover_every_option(self):
        import json
        from pathlib import Path

        base = Path(__file__).parent.parent / "custom_components" / "fluxcd_k8s"
        for name in ("strings.json", "translations/en.json"):
            states = json.loads((base / name).read_text())["entity"]["sensor"]["status"]["state"]
            assert set(states) == {"ready", "not_ready", "progressing", "suspended", "degraded"}


class TestReadyChangedAt:
    def test_alias_and_new_name_hold_the_same_value(self):
        from types import SimpleNamespace

        raw = {
            "metadata": {"name": "web", "namespace": "default"},
            "spec": {},
            "status": {"conditions": [{"type": "Ready", "status": "True", "lastTransitionTime": "2026-12-20T09:00:00Z"}]},
        }
        res = parse_flux_resource(raw, "Kustomization")
        sensor = FluxCDResourceSensor(
            SimpleNamespace(data={"Kustomization": [res]}), SimpleNamespace(entry_id=ENTRY_ID), res
        )
        sensor.hass = None
        attrs = sensor.extra_state_attributes
        assert attrs["ready_changed_at"] == "2026-12-20T09:00:00Z"
        assert attrs["reconcile_time"] == "2026-12-20T09:00:00Z"
