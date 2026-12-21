"""Tests for the FluxCD Kubernetes API client error handling."""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Load the real api module with enough stubs for it to import
# ---------------------------------------------------------------------------

_pkg_dir = Path(__file__).parent.parent / "custom_components" / "fluxcd_k8s"

# Pull the ApiException stub that conftest registered
_k8s_exc = sys.modules["kubernetes_asyncio.client.exceptions"]
ApiException = _k8s_exc.ApiException


def _ensure_k8s_client_attrs():
    """Add required attributes to the kubernetes_asyncio.client stub."""
    import types as _types

    k8s_client = sys.modules["kubernetes_asyncio.client"]
    if not hasattr(k8s_client, "ApiClient"):
        k8s_client.ApiClient = object
    if not hasattr(k8s_client, "CustomObjectsApi"):
        k8s_client.CustomObjectsApi = object
    if not hasattr(k8s_client, "ApisApi"):
        k8s_client.ApisApi = object
    if not hasattr(k8s_client, "VersionApi"):
        k8s_client.VersionApi = object
    if not hasattr(k8s_client, "Configuration"):
        k8s_client.Configuration = object

    k8s = sys.modules["kubernetes_asyncio"]
    if not hasattr(k8s, "client"):
        k8s.client = k8s_client
    k8s_config = sys.modules.get("kubernetes_asyncio.config")
    if k8s_config is None:
        k8s_config = _types.ModuleType("kubernetes_asyncio.config")
        sys.modules["kubernetes_asyncio.config"] = k8s_config
    if not hasattr(k8s, "config"):
        k8s.config = k8s_config


def _load_api_module():
    """Load the real api.py module, reusing existing stubs."""
    _ensure_k8s_client_attrs()

    full_name = "fluxcd_k8s._real_api"
    if full_name in sys.modules:
        return sys.modules[full_name]

    spec = importlib.util.spec_from_file_location(full_name, _pkg_dir / "api.py")
    module = importlib.util.module_from_spec(spec)
    module.__package__ = "fluxcd_k8s"
    sys.modules[full_name] = module
    spec.loader.exec_module(module)
    return module


_api_module = _load_api_module()
FluxKubernetesClient = _api_module.FluxKubernetesClient

# Imported by api.py via a relative import, so it is already in sys.modules.
_kubeconfig_module = sys.modules["fluxcd_k8s.kubeconfig"]
KubeconfigNotFound = _kubeconfig_module.KubeconfigNotFound


@pytest.fixture(autouse=True)
def _isolate_kubeconfig_search(monkeypatch):
    """Stop discovery from reaching a kubeconfig on the machine running tests.

    DEFAULT_SEARCH_DIRS points at /config and /root, which do exist on the
    systems this integration targets.
    """
    monkeypatch.delenv("KUBECONFIG", raising=False)
    monkeypatch.setattr(_kubeconfig_module, "DEFAULT_SEARCH_DIRS", ())


def _api_group(name: str, versions: list[str], preferred: str | None = None):
    """Build one entry of the APIGroupList that /apis returns."""
    return SimpleNamespace(
        name=name,
        versions=[SimpleNamespace(version=v) for v in versions],
        preferred_version=SimpleNamespace(version=preferred) if preferred else None,
    )


def _discovery(groups: list, resources: dict[tuple[str, str], list[str]]):
    """Return (ApisApi mock, CustomObjectsApi mock) answering discovery calls.

    ``groups`` is what /apis lists; ``resources`` maps (group, version) to the
    plurals that /apis/<group>/<version> lists.  A missing key answers 404.
    """
    apis_api = MagicMock()
    apis_api.get_api_versions = AsyncMock(return_value=SimpleNamespace(groups=groups))

    async def _get_api_resources(group, version):
        if (group, version) not in resources:
            raise ApiException(status=404)
        return SimpleNamespace(
            resources=[SimpleNamespace(name=n) for n in resources[(group, version)]]
        )

    custom_api = MagicMock()
    custom_api.get_api_resources = AsyncMock(side_effect=_get_api_resources)
    return apis_api, custom_api


def _no_flux_cluster():
    """Discovery mocks for a cluster with no Flux CRDs at all."""
    return _discovery([_api_group("apps", ["v1"], "v1")], {})


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestNotFoundHandling:
    """Verify that 404 ApiException is handled silently at DEBUG level."""

    @pytest.mark.asyncio
    async def test_404_does_not_emit_warning(self, caplog):
        """A 404 ApiException should be logged at DEBUG, not WARNING."""
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = object()

        apis_api, custom_api = _no_flux_cluster()
        with (
            patch.object(_api_module, "CustomObjectsApi", return_value=custom_api),
            patch.object(_api_module, "ApisApi", return_value=apis_api),
            patch.object(
                flux_client,
                "_async_list_flux_resource",
                side_effect=ApiException(status=404),
            ),
            patch.object(flux_client, "async_get_flux_controllers", new_callable=AsyncMock, return_value=[]),
            caplog.at_level(logging.WARNING, logger="custom_components.fluxcd_k8s.api"),
        ):
            await flux_client.async_get_all_flux_resources()

        warning_records = [
            record
            for record in caplog.records
            if record.levelno >= logging.WARNING
            and record.name == _api_module.__name__
        ]
        assert not warning_records

    @pytest.mark.asyncio
    async def test_404_emits_debug_log(self, caplog):
        """A 404 ApiException should produce a DEBUG log about the CRD being unavailable."""
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = object()

        apis_api, custom_api = _no_flux_cluster()
        with (
            patch.object(_api_module, "CustomObjectsApi", return_value=custom_api),
            patch.object(_api_module, "ApisApi", return_value=apis_api),
            patch.object(
                flux_client,
                "_async_list_flux_resource",
                side_effect=ApiException(status=404),
            ),
            patch.object(flux_client, "async_get_flux_controllers", new_callable=AsyncMock, return_value=[]),
            caplog.at_level(logging.DEBUG, logger=_api_module.__name__),
        ):
            await flux_client.async_get_all_flux_resources()

        debug_messages = [
            r.message
            for r in caplog.records
            if r.levelno == logging.DEBUG and r.name == _api_module.__name__
        ]
        assert any("not available on this cluster" in msg for msg in debug_messages)

    @pytest.mark.asyncio
    async def test_non_404_api_exception_emits_warning(self, caplog):
        """A non-404 ApiException (e.g. 403 Forbidden) should still log at WARNING."""
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = object()

        with (
            patch.object(_api_module, "CustomObjectsApi", return_value=MagicMock()),
            patch.object(
                flux_client,
                "_async_list_flux_resource",
                side_effect=ApiException(status=403, reason="Forbidden"),
            ),
            patch.object(flux_client, "async_get_flux_controllers", new_callable=AsyncMock, return_value=[]),
            caplog.at_level(logging.WARNING, logger="custom_components.fluxcd_k8s.api"),
        ):
            await flux_client.async_get_all_flux_resources()

        assert any(
            "Failed to fetch" in record.message
            for record in caplog.records
            if record.levelno >= logging.WARNING
        )

    @pytest.mark.asyncio
    async def test_generic_exception_emits_warning(self, caplog):
        """A generic (non-ApiException) error should still log at WARNING."""
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = object()

        with (
            patch.object(_api_module, "CustomObjectsApi", return_value=MagicMock()),
            patch.object(
                flux_client,
                "_async_list_flux_resource",
                side_effect=RuntimeError("unexpected"),
            ),
            patch.object(flux_client, "async_get_flux_controllers", new_callable=AsyncMock, return_value=[]),
            caplog.at_level(logging.WARNING, logger="custom_components.fluxcd_k8s.api"),
        ):
            await flux_client.async_get_all_flux_resources()

        assert any(
            "Failed to fetch" in record.message
            for record in caplog.records
            if record.levelno >= logging.WARNING
        )

    @pytest.mark.asyncio
    async def test_404_returns_empty_list_for_missing_crd(self):
        """Resources from a 404-failing CRD should simply be absent from results."""
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = object()

        apis_api, custom_api = _no_flux_cluster()
        with (
            patch.object(_api_module, "CustomObjectsApi", return_value=custom_api),
            patch.object(_api_module, "ApisApi", return_value=apis_api),
            patch.object(
                flux_client,
                "_async_list_flux_resource",
                side_effect=ApiException(status=404),
            ),
            patch.object(flux_client, "async_get_flux_controllers", new_callable=AsyncMock, return_value=[]),
        ):
            result = await flux_client.async_get_all_flux_resources()

        assert result == []


OCI_CRD = {
    "group": "source.toolkit.fluxcd.io",
    "version": "v1",
    "plural": "ocirepositories",
    "kind": "OCIRepository",
    "category": "Sources",
}
OCI_KEY = ("source.toolkit.fluxcd.io", "ocirepositories")


def _client_listing(versions_that_work: dict[str, list]):
    """Return (client, calls): listing answers per version, 404 for the rest."""
    flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
    flux_client._api_client = object()
    calls: list[str] = []

    async def _list(custom_api, group, version, plural, kind, category):
        calls.append(version)
        if version not in versions_that_work:
            raise ApiException(status=404)
        return versions_that_work[version]

    flux_client._async_list_flux_resource = _list
    return flux_client, calls


class TestVersionFallback:
    """A 404 makes the client ask the cluster which API version it serves."""

    @pytest.mark.asyncio
    async def test_known_version_needs_no_discovery(self):
        flux_client, calls = _client_listing({"v1": ["repo"]})
        apis_api, custom_api = _no_flux_cluster()

        with patch.object(_api_module, "ApisApi", return_value=apis_api):
            result = await flux_client._async_list_kind(custom_api, OCI_CRD)

        assert result == ["repo"]
        assert calls == ["v1"]
        apis_api.get_api_versions.assert_not_awaited()
        custom_api.get_api_resources.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_falls_back_to_the_version_the_cluster_serves(self, caplog):
        """An older Flux serves OCIRepository only as v1beta2."""
        flux_client, calls = _client_listing({"v1beta2": ["old-repo"]})
        apis_api, custom_api = _discovery(
            [_api_group("source.toolkit.fluxcd.io", ["v1beta2", "v1"], "v1")],
            {
                ("source.toolkit.fluxcd.io", "v1"): ["gitrepositories"],
                ("source.toolkit.fluxcd.io", "v1beta2"): ["ocirepositories"],
            },
        )

        with (
            patch.object(_api_module, "ApisApi", return_value=apis_api),
            caplog.at_level(logging.INFO, logger=_api_module.__name__),
        ):
            first = await flux_client._async_list_kind(custom_api, OCI_CRD)
            second = await flux_client._async_list_kind(custom_api, OCI_CRD)

        assert first == ["old-repo"]
        assert second == ["old-repo"]
        # v1 404s once, then the remembered version is used directly
        assert calls == ["v1", "v1beta2", "v1beta2"]
        assert flux_client._resolved_versions[OCI_KEY] == "v1beta2"
        apis_api.get_api_versions.assert_awaited_once()
        info = [r for r in caplog.records if r.levelno == logging.INFO]
        assert len(info) == 1
        assert "v1beta2" in info[0].getMessage()

    @pytest.mark.asyncio
    async def test_preferred_version_is_tried_first(self):
        flux_client, calls = _client_listing({"v2": ["a"], "v3": ["b"]})
        apis_api, custom_api = _discovery(
            [_api_group("source.toolkit.fluxcd.io", ["v2", "v3"], "v3")],
            {
                ("source.toolkit.fluxcd.io", "v2"): ["ocirepositories"],
                ("source.toolkit.fluxcd.io", "v3"): ["ocirepositories"],
            },
        )

        with patch.object(_api_module, "ApisApi", return_value=apis_api):
            result = await flux_client._async_list_kind(custom_api, OCI_CRD)

        assert result == ["b"]
        assert calls == ["v1", "v3"]

    @pytest.mark.asyncio
    async def test_missing_crd_is_skipped_until_the_recheck_time(self, caplog):
        flux_client, calls = _client_listing({})
        apis_api, custom_api = _no_flux_cluster()
        now = [1000.0]

        with (
            patch.object(_api_module, "ApisApi", return_value=apis_api),
            patch.object(_api_module, "time", SimpleNamespace(monotonic=lambda: now[0])),
            caplog.at_level(logging.DEBUG, logger=_api_module.__name__),
        ):
            assert await flux_client._async_list_kind(custom_api, OCI_CRD) == []
            assert calls == ["v1"]

            # Within the window: no request at all
            now[0] += _api_module.MISSING_CRD_RECHECK_SECONDS - 1
            assert await flux_client._async_list_kind(custom_api, OCI_CRD) == []
            assert calls == ["v1"]

            # After it: the cluster is asked again
            now[0] += 2
            assert await flux_client._async_list_kind(custom_api, OCI_CRD) == []
            assert calls == ["v1", "v1"]

        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("not available" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_crd_installed_later_is_picked_up_after_the_recheck_time(self):
        working: dict[str, list] = {}
        flux_client, calls = _client_listing(working)
        apis_api, custom_api = _no_flux_cluster()
        now = [1000.0]

        with (
            patch.object(_api_module, "ApisApi", return_value=apis_api),
            patch.object(_api_module, "time", SimpleNamespace(monotonic=lambda: now[0])),
        ):
            assert await flux_client._async_list_kind(custom_api, OCI_CRD) == []

            working["v1"] = ["new-repo"]  # Flux gets installed
            now[0] += _api_module.MISSING_CRD_RECHECK_SECONDS + 1
            assert await flux_client._async_list_kind(custom_api, OCI_CRD) == ["new-repo"]

        assert OCI_KEY not in flux_client._missing_until

    @pytest.mark.asyncio
    async def test_cached_version_removed_by_an_upgrade_is_rediscovered(self):
        """v1beta2 was cached; the cluster is upgraded and now serves only v1."""
        working = {"v1beta2": ["repo"]}
        flux_client, calls = _client_listing(working)
        flux_client._resolved_versions[OCI_KEY] = "v1beta2"
        apis_api, custom_api = _discovery(
            [_api_group("source.toolkit.fluxcd.io", ["v1"], "v1")],
            {("source.toolkit.fluxcd.io", "v1"): ["ocirepositories"]},
        )

        del working["v1beta2"]
        working["v1"] = ["repo"]
        with patch.object(_api_module, "ApisApi", return_value=apis_api):
            result = await flux_client._async_list_kind(custom_api, OCI_CRD)

        assert result == ["repo"]
        assert calls == ["v1beta2", "v1"]
        assert flux_client._resolved_versions[OCI_KEY] == "v1"

    @pytest.mark.asyncio
    async def test_cached_version_is_dropped_when_the_crd_is_removed(self):
        flux_client, calls = _client_listing({})
        flux_client._resolved_versions[OCI_KEY] = "v1beta2"
        apis_api, custom_api = _no_flux_cluster()

        with patch.object(_api_module, "ApisApi", return_value=apis_api):
            assert await flux_client._async_list_kind(custom_api, OCI_CRD) == []

        assert OCI_KEY not in flux_client._resolved_versions
        assert OCI_KEY in flux_client._missing_until

    @pytest.mark.asyncio
    async def test_404_for_a_served_version_is_not_cached_as_missing(self):
        """The kind exists at v1, so the 404 is about something else (namespace)."""
        flux_client, calls = _client_listing({})
        apis_api, custom_api = _discovery(
            [_api_group("source.toolkit.fluxcd.io", ["v1"], "v1")],
            {("source.toolkit.fluxcd.io", "v1"): ["ocirepositories"]},
        )

        with patch.object(_api_module, "ApisApi", return_value=apis_api):
            assert await flux_client._async_list_kind(custom_api, OCI_CRD) == []
            assert await flux_client._async_list_kind(custom_api, OCI_CRD) == []

        # Tried again on the next poll, no retry loop within one poll
        assert calls == ["v1", "v1"]
        assert OCI_KEY not in flux_client._missing_until
        assert OCI_KEY not in flux_client._resolved_versions

    @pytest.mark.asyncio
    async def test_discovery_failure_is_not_treated_as_missing(self, caplog):
        """A 403 on discovery warns once and the kind is tried again next poll."""
        flux_client, calls = _client_listing({})
        apis_api, custom_api = _no_flux_cluster()
        apis_api.get_api_versions = AsyncMock(side_effect=ApiException(status=403))

        with (
            patch.object(_api_module, "ApisApi", return_value=apis_api),
            caplog.at_level(logging.DEBUG, logger=_api_module.__name__),
        ):
            assert await flux_client._async_list_kind(custom_api, OCI_CRD) == []
            assert await flux_client._async_list_kind(custom_api, OCI_CRD) == []

        assert calls == ["v1", "v1"]
        assert OCI_KEY not in flux_client._missing_until
        warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert len(warnings) == 1
        assert "could not be looked up" in warnings[0].getMessage()

    @pytest.mark.asyncio
    async def test_discovery_failure_on_one_version_is_not_treated_as_missing(self):
        flux_client, calls = _client_listing({})
        apis_api, custom_api = _discovery(
            [_api_group("source.toolkit.fluxcd.io", ["v1"], "v1")], {}
        )
        custom_api.get_api_resources = AsyncMock(side_effect=ApiException(status=500))

        with patch.object(_api_module, "ApisApi", return_value=apis_api):
            assert await flux_client._async_list_kind(custom_api, OCI_CRD) == []

        assert OCI_KEY not in flux_client._missing_until

    @pytest.mark.asyncio
    async def test_non_404_error_is_raised(self):
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = object()
        flux_client._async_list_flux_resource = AsyncMock(
            side_effect=ApiException(status=403)
        )
        apis_api, custom_api = _no_flux_cluster()

        with (
            patch.object(_api_module, "ApisApi", return_value=apis_api),
            pytest.raises(ApiException),
        ):
            await flux_client._async_list_kind(custom_api, OCI_CRD)

        apis_api.get_api_versions.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_api_groups_are_fetched_once_per_poll(self):
        """Twelve missing kinds cost one /apis request, not twelve."""
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = object()
        apis_api, custom_api = _no_flux_cluster()

        with (
            patch.object(_api_module, "CustomObjectsApi", return_value=custom_api),
            patch.object(_api_module, "ApisApi", return_value=apis_api),
            patch.object(
                flux_client,
                "_async_list_flux_resource",
                side_effect=ApiException(status=404),
            ),
            patch.object(
                flux_client,
                "async_get_flux_controllers",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            await flux_client.async_get_all_flux_resources()
            assert apis_api.get_api_versions.await_count == 1
            await flux_client.async_get_all_flux_resources()

        # Second poll: every kind is inside its recheck window
        assert apis_api.get_api_versions.await_count == 1

    @pytest.mark.asyncio
    async def test_namespace_and_label_selector_are_kept_on_the_retry(self):
        flux_client = FluxKubernetesClient(
            hass=MagicMock(),
            access_mode="kubeconfig",
            namespace="apps",
            label_selector="team=a",
        )
        flux_client._api_client = object()
        apis_api, custom_api = _discovery(
            [_api_group("source.toolkit.fluxcd.io", ["v1beta2"], "v1beta2")],
            {("source.toolkit.fluxcd.io", "v1beta2"): ["ocirepositories"]},
        )

        async def _list_namespaced(group, version, namespace, plural, **kwargs):
            if version != "v1beta2":
                raise ApiException(status=404)
            return {"items": [{"metadata": {"name": "r", "namespace": namespace}}]}

        custom_api.list_namespaced_custom_object = AsyncMock(side_effect=_list_namespaced)

        with patch.object(_api_module, "ApisApi", return_value=apis_api):
            result = await flux_client._async_list_kind(custom_api, OCI_CRD)

        assert [r.name for r in result] == ["r"]
        for call in custom_api.list_namespaced_custom_object.await_args_list:
            assert call.kwargs["namespace"] == "apps"
            assert call.kwargs["label_selector"] == "team=a"
        assert custom_api.list_namespaced_custom_object.await_count == 2


class TestAsyncInit:
    """Tests for FluxKubernetesClient.async_init."""

    @pytest.mark.asyncio
    async def test_in_cluster_init_uses_executor_for_load_incluster_config(self):
        """load_incluster_config() must not run on the event loop."""
        hass = MagicMock()
        hass.async_add_executor_job = AsyncMock(return_value=None)

        load_incluster_config = MagicMock()
        _api_module.config.load_incluster_config = load_incluster_config

        flux_client = FluxKubernetesClient(
            hass=hass, access_mode=_api_module.ACCESS_MODE_IN_CLUSTER
        )
        created_api_client = object()
        flux_client._async_create_api_client = AsyncMock(return_value=created_api_client)

        await flux_client.async_init()

        hass.async_add_executor_job.assert_awaited_once_with(load_incluster_config)
        load_incluster_config.assert_not_called()
        flux_client._async_create_api_client.assert_awaited_once_with()
        assert flux_client._api_client is created_api_client

    @pytest.mark.asyncio
    async def test_init_requires_hass(self):
        """hass must be provided to guarantee non-blocking in-cluster config loading."""
        with pytest.raises(ValueError, match="hass is required"):
            FluxKubernetesClient(hass=None, access_mode=_api_module.ACCESS_MODE_IN_CLUSTER)

    @pytest.mark.asyncio
    async def test_kubeconfig_init_loads_kubeconfig_in_executor(self, tmp_path):
        """Kubeconfig file reads must happen in the executor to avoid loop blocking."""
        kubeconfig_file = tmp_path / ".kube" / "config"
        kubeconfig_file.parent.mkdir()
        kubeconfig_file.write_text("apiVersion: v1\n")

        hass = MagicMock()
        hass.config.config_dir = str(tmp_path)

        async def _run_in_executor(func, *args):
            return func(*args)

        hass.async_add_executor_job = AsyncMock(side_effect=_run_in_executor)

        kubeconfig_node = object()
        merger = MagicMock(config=kubeconfig_node)
        api_client = object()
        kube_config_module = MagicMock(KubeConfigMerger=MagicMock(return_value=merger))
        load_kube_config_from_dict = AsyncMock()

        with (
            patch.object(
                _api_module.config, "kube_config", kube_config_module, create=True
            ),
            patch.object(
                _api_module.config,
                "load_kube_config_from_dict",
                load_kube_config_from_dict,
                create=True,
            ),
        ):
            flux_client = FluxKubernetesClient(
                hass=hass,
                access_mode="kubeconfig",
                kubeconfig_path=str(kubeconfig_file),
            )
            flux_client._async_create_api_client = AsyncMock(return_value=api_client)

            await flux_client.async_init()

            hass.async_add_executor_job.assert_awaited_once_with(
                flux_client._load_kubeconfig,
                str(kubeconfig_file),
                _api_module.get_search_dirs_for_hass(hass),
            )
            kube_config_module.KubeConfigMerger.assert_called_once_with(
                str(kubeconfig_file)
            )
            load_kube_config_from_dict.assert_awaited_once()
            called_kwargs = load_kube_config_from_dict.await_args.kwargs
            assert called_kwargs["config_dict"] is kubeconfig_node
            flux_client._async_create_api_client.assert_awaited_once_with(
                called_kwargs["client_configuration"]
            )
            assert flux_client._api_client is api_client

    @pytest.mark.asyncio
    async def test_kubeconfig_init_expands_home_shortcut(self, tmp_path, monkeypatch):
        """A '~/.kube/config' path must be expanded before the file is read."""
        monkeypatch.setenv("HOME", str(tmp_path))
        kubeconfig_file = tmp_path / ".kube" / "config"
        kubeconfig_file.parent.mkdir()
        kubeconfig_file.write_text("apiVersion: v1\n")

        hass = MagicMock()
        hass.config.config_dir = str(tmp_path)

        async def _run_in_executor(func, *args):
            return func(*args)

        hass.async_add_executor_job = AsyncMock(side_effect=_run_in_executor)

        merger = MagicMock(config={"apiVersion": "v1"})
        kube_config_module = MagicMock(KubeConfigMerger=MagicMock(return_value=merger))

        with (
            patch.object(
                _api_module.config, "kube_config", kube_config_module, create=True
            ),
            patch.object(
                _api_module.config,
                "load_kube_config_from_dict",
                AsyncMock(),
                create=True,
            ),
        ):
            flux_client = FluxKubernetesClient(
                hass=hass,
                access_mode="kubeconfig",
                kubeconfig_path="~/.kube/config",
            )
            flux_client._async_create_api_client = AsyncMock(return_value=object())

            await flux_client.async_init()

        kube_config_module.KubeConfigMerger.assert_called_once_with(
            str(kubeconfig_file)
        )

    @pytest.mark.asyncio
    async def test_kubeconfig_init_raises_when_no_kubeconfig_found(
        self, tmp_path, monkeypatch
    ):
        """A missing kubeconfig must fail with a clear, actionable error."""
        monkeypatch.delenv("KUBECONFIG", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))

        hass = MagicMock()
        hass.config.config_dir = str(tmp_path)

        async def _run_in_executor(func, *args):
            return func(*args)

        hass.async_add_executor_job = AsyncMock(side_effect=_run_in_executor)

        flux_client = FluxKubernetesClient(
            hass=hass,
            access_mode="kubeconfig",
            kubeconfig_path=str(tmp_path / "nope" / "kubeconfig"),
        )

        with pytest.raises(KubeconfigNotFound, match="No kubeconfig file"):
            await flux_client.async_init()

    @pytest.mark.asyncio
    async def test_kubeconfig_init_reports_an_unparseable_file(self, tmp_path):
        """A file that exists but is not kubeconfig YAML must name the file.

        KubeConfigMerger fails inside the library on an empty file, so the
        error has to be translated rather than allowed to escape raw.
        """
        kubeconfig_file = tmp_path / "kubeconfig"
        kubeconfig_file.write_text("")

        hass = MagicMock()
        hass.config.config_dir = str(tmp_path)

        async def _run_in_executor(func, *args):
            return func(*args)

        hass.async_add_executor_job = AsyncMock(side_effect=_run_in_executor)

        kube_config_module = MagicMock(
            KubeConfigMerger=MagicMock(
                side_effect=TypeError("'NoneType' object does not support item assignment")
            )
        )

        with patch.object(
            _api_module.config, "kube_config", kube_config_module, create=True
        ):
            flux_client = FluxKubernetesClient(
                hass=hass,
                access_mode="kubeconfig",
                kubeconfig_path=str(kubeconfig_file),
            )

            with pytest.raises(KubeconfigNotFound, match="is empty or is not"):
                await flux_client.async_init()

    @pytest.mark.asyncio
    async def test_async_create_api_client_offloads_ssl_context_creation(self):
        """SSL context creation (incl. cert loading) must run in executor."""
        FluxKubernetesClient._cached_user_agent = None
        ssl_context = MagicMock()
        hass = MagicMock()
        hass.async_add_executor_job = AsyncMock(side_effect=[ssl_context, "35.0.1"])
        flux_client = FluxKubernetesClient(hass=hass, access_mode="kubeconfig")

        client_configuration = MagicMock()
        client_configuration.ssl_ca_cert = "/ca.crt"
        client_configuration.cert_file = "/tls.crt"
        client_configuration.key_file = "/tls.key"
        client_configuration.connection_pool_maxsize = 8
        client_configuration.tls_server_name = None
        client_configuration.proxy = None
        client_configuration.proxy_headers = None
        client_configuration.client_side_validation = True
        client_configuration.verify_ssl = True
        client_configuration.disable_strict_ssl_verification = False

        captured = {}

        def _build_api_client(configuration, context, user_agent):
            captured["cert_file_during_build"] = configuration.cert_file
            captured["key_file_during_build"] = configuration.key_file
            captured["context_during_build"] = context
            captured["user_agent_during_build"] = user_agent
            return object()

        flux_client._build_api_client_with_ssl_context = MagicMock(side_effect=_build_api_client)
        await flux_client._async_create_api_client(client_configuration)

        hass.async_add_executor_job.assert_any_await(
            flux_client._create_ssl_context,
            "/ca.crt",
            "/tls.crt",
            "/tls.key",
            True,
            False,
        )
        hass.async_add_executor_job.assert_any_await(
            flux_client._get_kubernetes_asyncio_version
        )
        assert captured["cert_file_during_build"] is None
        assert captured["key_file_during_build"] is None
        assert captured["context_during_build"] is ssl_context
        assert captured["user_agent_during_build"] == "OpenAPI-Generator/35.0.1/python"
        assert client_configuration.cert_file == "/tls.crt"
        assert client_configuration.key_file == "/tls.key"


class TestSslContext:
    """The SSL context follows the kubeconfig's TLS settings like the library does."""

    def test_verifies_by_default(self):
        import ssl

        context = FluxKubernetesClient._create_ssl_context(None, None, None)
        assert context.check_hostname is True
        assert context.verify_mode == ssl.CERT_REQUIRED

    def test_insecure_skip_tls_verify(self):
        """insecure-skip-tls-verify: true (verify_ssl False) turns checks off."""
        import ssl

        context = FluxKubernetesClient._create_ssl_context(
            None, None, None, verify_ssl=False
        )
        assert context.check_hostname is False
        assert context.verify_mode == ssl.CERT_NONE

    def test_disable_strict_ssl_verification(self):
        import ssl

        strict = FluxKubernetesClient._create_ssl_context(None, None, None)
        relaxed = FluxKubernetesClient._create_ssl_context(
            None, None, None, disable_strict_ssl_verification=True
        )
        assert not relaxed.verify_flags & ssl.VERIFY_X509_STRICT
        # Python 3.13+ sets the strict flag by default; on older Pythons both lack it
        assert relaxed.verify_flags == strict.verify_flags & ~ssl.VERIFY_X509_STRICT


class TestNewKindFetchers:
    """The new kinds are listed with the right group, version and plural."""

    async def _listed(self, method_name: str) -> list[tuple[str, str, str]]:
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = object()
        calls: list[tuple[str, str, str]] = []

        async def _list(custom_api, group, version, plural, kind, category):
            calls.append((group, version, plural))
            return []

        with (
            patch.object(_api_module, "CustomObjectsApi", return_value=MagicMock()),
            patch.object(flux_client, "_async_list_flux_resource", side_effect=_list),
            patch.object(flux_client, "async_get_flux_controllers", new_callable=AsyncMock, return_value=[]),
        ):
            await getattr(flux_client, method_name)()
        return calls

    @pytest.mark.asyncio
    async def test_single_kind_fetchers(self):
        expected = {
            "async_fetch_imagerepositories": ("image.toolkit.fluxcd.io", "v1", "imagerepositories"),
            "async_fetch_imagepolicies": ("image.toolkit.fluxcd.io", "v1", "imagepolicies"),
            "async_fetch_imageupdateautomations": ("image.toolkit.fluxcd.io", "v1", "imageupdateautomations"),
            "async_fetch_receivers": ("notification.toolkit.fluxcd.io", "v1", "receivers"),
            "async_fetch_fluxreports": ("fluxcd.controlplane.io", "v1", "fluxreports"),
        }
        for method, call in expected.items():
            assert await self._listed(method) == [call], method

    @pytest.mark.asyncio
    async def test_automation_group_has_exactly_four_kinds(self):
        plurals = {c[2] for c in await self._listed("async_fetch_automation")}
        assert plurals == {"imagerepositories", "imagepolicies", "imageupdateautomations", "receivers"}

    @pytest.mark.asyncio
    async def test_existing_groups_keep_their_members(self):
        sources = {c[2] for c in await self._listed("async_fetch_sources")}
        assert sources == {
            "artifactgenerators", "buckets", "externalartifacts", "gitrepositories",
            "helmcharts", "helmrepositories", "ocirepositories", "resourcesetinputproviders",
        }
        deployments = {c[2] for c in await self._listed("async_fetch_deployments")}
        assert deployments == {"fluxinstances", "helmreleases", "kustomizations", "resourcesets"}

    @pytest.mark.asyncio
    async def test_poll_includes_every_new_kind(self):
        plurals = {c[2] for c in await self._listed("async_get_all_flux_resources")}
        assert {
            "imagerepositories", "imagepolicies", "imageupdateautomations",
            "receivers", "fluxreports",
        } <= plurals
        assert len(plurals) == 17

    @pytest.mark.asyncio
    async def test_flux_report_is_read_from_the_controller_namespace(self):
        """FluxReport lives in the operator's namespace: it is listed there,
        without the label selector, whatever namespace the entry watches."""
        flux_client = FluxKubernetesClient(
            hass=MagicMock(),
            access_mode="kubeconfig",
            namespace="apps",
            label_selector="team=a",
            controller_namespace="flux-ops",
        )
        flux_client._api_client = object()
        custom_api = MagicMock()
        custom_api.list_namespaced_custom_object = AsyncMock(return_value={"items": []})
        with patch.object(_api_module, "CustomObjectsApi", return_value=custom_api):
            await flux_client.async_fetch_fluxreports()
        custom_api.list_namespaced_custom_object.assert_awaited_once_with(
            group="fluxcd.controlplane.io",
            version="v1",
            namespace="flux-ops",
            plural="fluxreports",
        )

    @pytest.mark.asyncio
    async def test_flux_report_with_all_namespaces_watched(self):
        """Watching every namespace still reads the report from the controller namespace."""
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = object()
        custom_api = MagicMock()
        custom_api.list_namespaced_custom_object = AsyncMock(return_value={"items": []})
        custom_api.list_cluster_custom_object = AsyncMock(return_value={"items": []})
        with patch.object(_api_module, "CustomObjectsApi", return_value=custom_api):
            await flux_client.async_fetch_fluxreports()
        custom_api.list_cluster_custom_object.assert_not_awaited()
        assert custom_api.list_namespaced_custom_object.await_args.kwargs["namespace"] == "flux-system"

    @pytest.mark.asyncio
    async def test_other_kinds_keep_namespace_and_selector(self):
        flux_client = FluxKubernetesClient(
            hass=MagicMock(),
            access_mode="kubeconfig",
            namespace="apps",
            label_selector="team=a",
            controller_namespace="flux-ops",
        )
        flux_client._api_client = object()
        custom_api = MagicMock()
        custom_api.list_namespaced_custom_object = AsyncMock(return_value={"items": []})
        with patch.object(_api_module, "CustomObjectsApi", return_value=custom_api):
            await flux_client.async_fetch_kustomizations()
        custom_api.list_namespaced_custom_object.assert_awaited_once_with(
            group="kustomize.toolkit.fluxcd.io",
            version="v1",
            namespace="apps",
            plural="kustomizations",
            label_selector="team=a",
        )

    @pytest.mark.asyncio
    async def test_missing_image_crds_are_skipped(self):
        """A cluster without the image controllers: 404, discovery says absent, empty result."""
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = object()
        apis_api, custom_api = _no_flux_cluster()
        with (
            patch.object(_api_module, "CustomObjectsApi", return_value=custom_api),
            patch.object(_api_module, "ApisApi", return_value=apis_api),
            patch.object(flux_client, "_async_list_flux_resource", side_effect=ApiException(status=404)),
        ):
            assert await flux_client.async_fetch_imagepolicies() == []
        assert ("image.toolkit.fluxcd.io", "imagepolicies") in flux_client._missing_until


class TestControllerNamespace:
    """Controller Deployments come from the configured controller namespace."""

    @staticmethod
    def _apps_api(items=None, exc=None):
        apps = MagicMock()
        if exc is not None:
            apps.list_namespaced_deployment = AsyncMock(side_effect=exc)
        else:
            response = MagicMock()
            response.items = items or []
            apps.list_namespaced_deployment = AsyncMock(return_value=response)
        return apps

    @pytest.mark.asyncio
    async def test_default_is_flux_system(self):
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = MagicMock()
        apps = self._apps_api()
        with patch.object(_api_module.client, "AppsV1Api", create=True, return_value=apps):
            await flux_client.async_get_flux_controllers()
        apps.list_namespaced_deployment.assert_awaited_once_with(namespace="flux-system")

    @pytest.mark.asyncio
    async def test_configured_namespace_is_used(self):
        flux_client = FluxKubernetesClient(
            hass=MagicMock(), access_mode="kubeconfig", controller_namespace="flux-ops"
        )
        flux_client._api_client = MagicMock()
        apps = self._apps_api()
        with patch.object(_api_module.client, "AppsV1Api", create=True, return_value=apps):
            await flux_client.async_get_flux_controllers()
        apps.list_namespaced_deployment.assert_awaited_once_with(namespace="flux-ops")

    def test_blank_controller_namespace_falls_back(self):
        flux_client = FluxKubernetesClient(
            hass=MagicMock(), access_mode="kubeconfig", controller_namespace=""
        )
        assert flux_client._controller_namespace == "flux-system"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("exc", "expected"),
        [(None, True), (ApiException(status=400), False), (ApiException(status=403), True),
         (ApiException(status=404), True), (ApiException(status=401), True)],
    )
    async def test_label_selector_check(self, exc, expected):
        flux_client = FluxKubernetesClient(
            hass=MagicMock(), access_mode="kubeconfig", controller_namespace="flux-ops"
        )
        flux_client._api_client = MagicMock()
        apps = self._apps_api(exc=exc)
        with patch.object(_api_module.client, "AppsV1Api", create=True, return_value=apps):
            assert await flux_client.async_check_label_selector("app in (a") is expected
        apps.list_namespaced_deployment.assert_awaited_once_with(
            namespace="flux-ops", label_selector="app in (a", limit=1
        )

    @pytest.mark.asyncio
    async def test_label_selector_check_raises_server_errors(self):
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = MagicMock()
        apps = self._apps_api(exc=ApiException(status=500))
        with (
            patch.object(_api_module.client, "AppsV1Api", create=True, return_value=apps),
            pytest.raises(ApiException),
        ):
            await flux_client.async_check_label_selector("app=a")


def _kustomization(name):
    return {
        "metadata": {"name": name, "namespace": "apps"},
        "spec": {},
        "status": {"conditions": [{"type": "Ready", "status": "True"}]},
    }


class TestCompleteKinds:
    """A kind counts as read completely only when nothing went wrong."""

    async def _poll(self, list_result=None, list_exc=None, controllers=None, discovery=None):
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = MagicMock()
        if discovery is not None:
            apis_api, custom_api = discovery
        else:
            apis_api, custom_api = _no_flux_cluster()

        async def _list(**kwargs):
            if kwargs["plural"] != "kustomizations":
                return {"items": []}
            if list_exc is not None:
                raise list_exc
            return list_result

        custom_api.list_cluster_custom_object = AsyncMock(side_effect=_list)
        with (
            patch.object(_api_module, "CustomObjectsApi", return_value=custom_api),
            patch.object(_api_module, "ApisApi", return_value=apis_api),
            patch.object(
                flux_client, "async_get_flux_controllers", new_callable=AsyncMock,
                return_value=controllers or [],
            ),
        ):
            await flux_client.async_get_all_flux_resources()
        return flux_client.complete_kinds

    @pytest.mark.asyncio
    async def test_successful_list_is_complete(self):
        kinds = await self._poll({"items": [_kustomization("web")]})
        assert "Kustomization" in kinds
        assert "GitRepository" in kinds  # listed fine, empty

    @pytest.mark.asyncio
    async def test_continue_token_is_incomplete(self):
        kinds = await self._poll({"items": [_kustomization("web")], "metadata": {"continue": "abc"}})
        assert "Kustomization" not in kinds

    @pytest.mark.asyncio
    async def test_parse_failure_is_incomplete(self):
        def _parse(item, kind, category):
            raise ValueError("bad")

        with patch.object(_api_module, "parse_flux_resource", side_effect=_parse):
            kinds = await self._poll({"items": [_kustomization("web")]})
        assert "Kustomization" not in kinds

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [401, 403, 500])
    async def test_api_error_is_incomplete(self, status):
        kinds = await self._poll(list_exc=ApiException(status=status))
        assert "Kustomization" not in kinds

    @pytest.mark.asyncio
    async def test_not_installed_is_incomplete(self):
        """404 and discovery says the kind is not served: no proof anything was deleted."""
        kinds = await self._poll(list_exc=ApiException(status=404))
        assert "Kustomization" not in kinds

    @pytest.mark.asyncio
    async def test_discovery_failure_is_incomplete(self):
        apis_api, custom_api = _no_flux_cluster()
        apis_api.get_api_versions = AsyncMock(side_effect=ApiException(status=403))
        kinds = await self._poll(list_exc=ApiException(status=404), discovery=(apis_api, custom_api))
        assert "Kustomization" not in kinds

    @pytest.mark.asyncio
    async def test_each_poll_starts_fresh(self):
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = MagicMock()
        apis_api, custom_api = _no_flux_cluster()
        results = iter([{"items": []}, ApiException(status=403)])

        async def _list(**kwargs):
            if kwargs["plural"] != "kustomizations":
                return {"items": []}
            result = next(results)
            if isinstance(result, Exception):
                raise result
            return result

        custom_api.list_cluster_custom_object = AsyncMock(side_effect=_list)
        with (
            patch.object(_api_module, "CustomObjectsApi", return_value=custom_api),
            patch.object(_api_module, "ApisApi", return_value=apis_api),
            patch.object(flux_client, "async_get_flux_controllers", new_callable=AsyncMock, return_value=[]),
        ):
            await flux_client.async_get_all_flux_resources()
            assert "Kustomization" in flux_client.complete_kinds
            await flux_client.async_get_all_flux_resources()
            assert "Kustomization" not in flux_client.complete_kinds


class TestControllersComplete:
    @staticmethod
    def _deployment(name):
        dep = MagicMock()
        dep.metadata.name = name
        return dep

    async def _run(self, items, cont=None, parse_exc=None, list_exc=None):
        flux_client = FluxKubernetesClient(hass=MagicMock(), access_mode="kubeconfig")
        flux_client._api_client = MagicMock()
        flux_client._api_client.sanitize_for_serialization = MagicMock(side_effect=lambda d: {})
        apps = MagicMock()
        if list_exc is not None:
            apps.list_namespaced_deployment = AsyncMock(side_effect=list_exc)
        else:
            response = MagicMock()
            response.items = items
            response.metadata._continue = cont
            apps.list_namespaced_deployment = AsyncMock(return_value=response)
        parse = MagicMock(side_effect=parse_exc) if parse_exc else MagicMock(return_value=MagicMock())
        with (
            patch.object(_api_module.client, "AppsV1Api", create=True, return_value=apps),
            patch.object(_api_module, "parse_controller_deployment", parse),
        ):
            flux_client._poll_complete = set()
            await flux_client.async_get_flux_controllers()
        return flux_client._poll_complete

    @pytest.mark.asyncio
    async def test_success(self):
        assert "ControllerComponent" in await self._run([self._deployment("source-controller")])

    @pytest.mark.asyncio
    async def test_parse_failure(self):
        assert "ControllerComponent" not in await self._run(
            [self._deployment("source-controller")], parse_exc=ValueError("bad")
        )

    @pytest.mark.asyncio
    async def test_unrelated_deployments_are_not_parsed(self):
        """Only controller Deployments count; others are skipped, not failures."""
        assert "ControllerComponent" in await self._run(
            [self._deployment("my-app")], parse_exc=ValueError("not called")
        )

    @pytest.mark.asyncio
    async def test_list_error(self):
        assert "ControllerComponent" not in await self._run([], list_exc=ApiException(status=403))

    @pytest.mark.asyncio
    async def test_continue_token(self):
        assert "ControllerComponent" not in await self._run([], cont="abc")


class TestRbacManifest:
    """rbac.yaml grants list on every kind the integration polls."""

    @staticmethod
    def _rules() -> list[tuple[list[str], list[str], list[str]]]:
        """Parse the ClusterRole into (apiGroups, resources, verbs) rules (no YAML lib)."""
        text = (Path(__file__).parent.parent / "rbac.yaml").read_text()
        cluster_role = text.split("kind: ClusterRole\n", 1)[1].split("\n---", 1)[0]
        rules: list[tuple[list[str], list[str], list[str]]] = []
        section = None
        for raw_line in cluster_role.splitlines():
            line = raw_line.strip()
            if line.startswith("- apiGroups:"):
                rules.append(([], [], []))
                section = 0
            elif line == "resources:":
                section = 1
            elif line == "verbs:":
                section = 2
            elif line.startswith("- ") and rules and section is not None:
                rules[-1][section].append(line[2:].strip())
        return rules

    def test_every_polled_kind_can_be_listed(self):
        from fluxcd_k8s.const import FLUX_RESOURCES

        rules = self._rules()
        assert rules
        for crd in FLUX_RESOURCES:
            assert any(
                crd["group"] in groups and crd["plural"] in resources and "list" in verbs
                for groups, resources, verbs in rules
            ), crd["kind"]
