"""Tests for config_flow async behavior."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

_PKG_DIR = Path(__file__).parent.parent / "custom_components" / "fluxcd_k8s"


def _stub_module(name: str) -> types.ModuleType:
    """Create and register a stub module by dotted name."""
    mod = types.ModuleType(name)
    sys.modules[name] = mod
    return mod


def _ensure_import_stubs() -> None:
    """Ensure modules imported by config_flow.py exist for tests."""
    if "voluptuous" not in sys.modules:
        vol = _stub_module("voluptuous")
        vol.Schema = lambda *args, **kwargs: object()
        vol.Required = lambda *args, **kwargs: object()
        vol.Optional = lambda *args, **kwargs: object()
        vol.In = lambda *args, **kwargs: object()
        vol.All = lambda *args, **kwargs: object()
        vol.Coerce = lambda *args, **kwargs: object()
        vol.Range = lambda *args, **kwargs: object()

    # conftest already provides core HA stubs; extend what config_flow imports.
    ha_exceptions = sys.modules.get("homeassistant.exceptions") or _stub_module(
        "homeassistant.exceptions"
    )
    if not hasattr(ha_exceptions, "HomeAssistantError"):
        ha_exceptions.HomeAssistantError = type("HomeAssistantError", (Exception,), {})

    ha_def = sys.modules.get("homeassistant.data_entry_flow") or _stub_module(
        "homeassistant.data_entry_flow"
    )
    if not hasattr(ha_def, "FlowResult"):
        ha_def.FlowResult = dict

    ha_cfg = sys.modules.get("homeassistant.config_entries") or _stub_module(
        "homeassistant.config_entries"
    )
    if not hasattr(ha_cfg, "ConfigFlow"):
        class _StubConfigFlow:  # noqa: D401, D101
            def __init_subclass__(cls, **kwargs):
                super().__init_subclass__()

        ha_cfg.ConfigFlow = _StubConfigFlow
    if not hasattr(ha_cfg, "OptionsFlow"):
        ha_cfg.OptionsFlow = type("OptionsFlow", (), {})
    if not hasattr(ha_cfg, "UnknownEntry"):
        ha_cfg.UnknownEntry = type("UnknownEntry", (Exception,), {})


def _load_config_flow_module():
    """Load config_flow.py with stubs (without Home Assistant installed)."""
    _ensure_import_stubs()

    full_name = "fluxcd_k8s._real_config_flow"
    if full_name in sys.modules:
        return sys.modules[full_name]

    spec = importlib.util.spec_from_file_location(full_name, _PKG_DIR / "config_flow.py")
    module = importlib.util.module_from_spec(spec)
    module.__package__ = "fluxcd_k8s"
    sys.modules[full_name] = module
    spec.loader.exec_module(module)
    return module


_config_flow = _load_config_flow_module()
_const = sys.modules["fluxcd_k8s.const"]
_kubeconfig = sys.modules["fluxcd_k8s.kubeconfig"]


@pytest.fixture(autouse=True)
def _isolate_kubeconfig_search(monkeypatch):
    """Stop discovery from reaching a kubeconfig on the machine running tests."""
    monkeypatch.delenv("KUBECONFIG", raising=False)
    monkeypatch.setattr(_kubeconfig, "DEFAULT_SEARCH_DIRS", ())


def _hass_with_config_dir(config_dir: str = "/config") -> AsyncMock:
    """Return a hass mock whose config directory is a real string."""
    hass = AsyncMock()
    hass.config = MagicMock()
    hass.config.config_dir = config_dir
    return hass


class TestValidateInput:
    @pytest.mark.asyncio
    async def test_kubeconfig_path_check_runs_in_executor(self):
        hass = _hass_with_config_dir()
        hass.async_add_executor_job = AsyncMock(
            side_effect=_kubeconfig.KubeconfigNotFound(
                "No kubeconfig file found at '/does/not/exist'."
            )
        )

        data = {
            _const.CONF_ACCESS_MODE: _const.ACCESS_MODE_KUBECONFIG,
            _const.CONF_KUBECONFIG_PATH: "/does/not/exist",
        }

        with pytest.raises(_config_flow.InvalidKubeconfigPath, match="does/not/exist"):
            await _config_flow.validate_input(hass, data)

        hass.async_add_executor_job.assert_awaited_once_with(
            _config_flow.require_kubeconfig_path,
            "/does/not/exist",
            _config_flow.get_search_dirs_for_hass(hass),
        )

    @pytest.mark.asyncio
    async def test_kubeconfig_valid_path_passes_hass_to_client(self):
        hass = _hass_with_config_dir()
        hass.async_add_executor_job = AsyncMock(return_value="/does/exist")

        mock_client = MagicMock()
        mock_client.async_init = AsyncMock(return_value=None)
        mock_client.async_test_connection = AsyncMock(return_value=True)
        mock_client.async_close = AsyncMock(return_value=None)

        data = {
            _const.CONF_ACCESS_MODE: _const.ACCESS_MODE_KUBECONFIG,
            _const.CONF_KUBECONFIG_PATH: "/does/exist",
        }

        with patch.object(
            _config_flow, "FluxKubernetesClient", return_value=mock_client
        ) as mock_client_class:
            result = await _config_flow.validate_input(hass, data)

        hass.async_add_executor_job.assert_awaited_once_with(
            _config_flow.require_kubeconfig_path,
            "/does/exist",
            _config_flow.get_search_dirs_for_hass(hass),
        )
        mock_client_class.assert_called_once_with(
            hass=hass,
            access_mode=_const.ACCESS_MODE_KUBECONFIG,
            kubeconfig_path="/does/exist",
            namespace=_const.DEFAULT_NAMESPACE,
            label_selector="",
            controller_namespace="flux-system",
        )
        mock_client.async_init.assert_awaited_once()
        mock_client.async_test_connection.assert_awaited_once()
        mock_client.async_close.assert_awaited_once()
        assert result["title"] == "FluxCD (all namespaces)"

    @pytest.mark.asyncio
    async def test_tilde_kubeconfig_path_is_accepted(self, tmp_path, monkeypatch):
        """'~/.kube/config' must resolve instead of being rejected as missing."""
        monkeypatch.setenv("HOME", str(tmp_path))
        kube_dir = tmp_path / ".kube"
        kube_dir.mkdir()
        (kube_dir / "config").write_text("apiVersion: v1\n")

        hass = _hass_with_config_dir(str(tmp_path))

        async def _run_in_executor(func, *args):
            return func(*args)

        hass.async_add_executor_job = AsyncMock(side_effect=_run_in_executor)

        mock_client = MagicMock()
        mock_client.async_init = AsyncMock(return_value=None)
        mock_client.async_test_connection = AsyncMock(return_value=True)
        mock_client.async_close = AsyncMock(return_value=None)

        data = {
            _const.CONF_ACCESS_MODE: _const.ACCESS_MODE_KUBECONFIG,
            _const.CONF_KUBECONFIG_PATH: "~/.kube/config",
        }

        with patch.object(
            _config_flow, "FluxKubernetesClient", return_value=mock_client
        ) as mock_client_class:
            result = await _config_flow.validate_input(hass, data)

        # The unexpanded path is stored; expansion happens when it is used.
        assert mock_client_class.call_args.kwargs["kubeconfig_path"] == "~/.kube/config"
        assert result["title"] == "FluxCD (all namespaces)"

    @pytest.mark.asyncio
    async def test_empty_kubeconfig_path_discovers_config_dir_file(
        self, tmp_path, monkeypatch
    ):
        """An empty path falls back to a 'kubeconfig' file in the HA config dir."""
        monkeypatch.delenv("KUBECONFIG", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
        (tmp_path / "kubeconfig").write_text("apiVersion: v1\n")

        hass = _hass_with_config_dir(str(tmp_path))

        async def _run_in_executor(func, *args):
            return func(*args)

        hass.async_add_executor_job = AsyncMock(side_effect=_run_in_executor)

        mock_client = MagicMock()
        mock_client.async_init = AsyncMock(return_value=None)
        mock_client.async_test_connection = AsyncMock(return_value=True)
        mock_client.async_close = AsyncMock(return_value=None)

        data = {
            _const.CONF_ACCESS_MODE: _const.ACCESS_MODE_KUBECONFIG,
            _const.CONF_KUBECONFIG_PATH: "",
        }

        with patch.object(
            _config_flow, "FluxKubernetesClient", return_value=mock_client
        ):
            result = await _config_flow.validate_input(hass, data)

        assert result["title"] == "FluxCD (all namespaces)"

    @pytest.mark.asyncio
    async def test_kubeconfig_lost_during_validation_is_a_path_error(self):
        """KubeconfigNotFound must not be flattened into 'cannot connect'.

        The pre-check and the actual load are two separate filesystem scans, so
        the file can disappear in between; the user needs the path message.
        """
        hass = _hass_with_config_dir()
        hass.async_add_executor_job = AsyncMock(return_value="/was/here")

        mock_client = MagicMock()
        mock_client.async_init = AsyncMock(
            side_effect=_kubeconfig.KubeconfigNotFound("No kubeconfig file found.")
        )
        mock_client.async_close = AsyncMock(return_value=None)

        data = {
            _const.CONF_ACCESS_MODE: _const.ACCESS_MODE_KUBECONFIG,
            _const.CONF_KUBECONFIG_PATH: "/was/here",
        }

        with (
            patch.object(_config_flow, "FluxKubernetesClient", return_value=mock_client),
            pytest.raises(_config_flow.InvalidKubeconfigPath),
        ):
            await _config_flow.validate_input(hass, data)

        mock_client.async_close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_missing_path_error_names_what_was_tried(self, tmp_path, monkeypatch):
        """The raised message must be the real, path-specific KubeconfigNotFound text.

        Regression coverage for a report where '~/.kube/config' failed silently on
        Home Assistant OS: the exception now names what '~' actually expanded to.
        """
        monkeypatch.setenv("HOME", str(tmp_path))  # nothing at tmp_path/.kube/config
        hass = _hass_with_config_dir(str(tmp_path))

        async def _run_in_executor(func, *args):
            return func(*args)

        hass.async_add_executor_job = AsyncMock(side_effect=_run_in_executor)

        data = {
            _const.CONF_ACCESS_MODE: _const.ACCESS_MODE_KUBECONFIG,
            _const.CONF_KUBECONFIG_PATH: "~/.kube/config",
        }

        with pytest.raises(_config_flow.InvalidKubeconfigPath) as exc_info:
            await _config_flow.validate_input(hass, data)

        message = str(exc_info.value)
        assert "~/.kube/config" in message
        assert str(tmp_path / ".kube" / "config") in message
        assert "Home Assistant container" in message

    @pytest.mark.asyncio
    async def test_in_cluster_mode_skips_kubeconfig_lookup(self):
        """In-cluster mode must not look for a kubeconfig file."""
        hass = _hass_with_config_dir()
        hass.async_add_executor_job = AsyncMock()

        mock_client = MagicMock()
        mock_client.async_init = AsyncMock(return_value=None)
        mock_client.async_test_connection = AsyncMock(return_value=True)
        mock_client.async_close = AsyncMock(return_value=None)

        data = {_const.CONF_ACCESS_MODE: _const.ACCESS_MODE_IN_CLUSTER}

        with patch.object(
            _config_flow, "FluxKubernetesClient", return_value=mock_client
        ):
            result = await _config_flow.validate_input(hass, data)

        hass.async_add_executor_job.assert_not_awaited()
        assert result["title"] == "FluxCD (all namespaces)"


class TestAsyncStepUser:
    """Tests for ConfigFlow.async_step_user's error/placeholder wiring."""

    def _make_flow(self, hass) -> object:
        flow = _config_flow.ConfigFlow()
        flow.hass = hass
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = MagicMock(return_value=None)
        flow.async_show_form = MagicMock(side_effect=lambda **kwargs: kwargs)
        flow.async_create_entry = MagicMock(side_effect=lambda **kwargs: kwargs)
        return flow

    @pytest.mark.asyncio
    async def test_invalid_kubeconfig_path_detail_reaches_the_form(self):
        """The specific KubeconfigNotFound message must reach description_placeholders.

        This is what makes a '~ doesn't work on HA OS' failure self-diagnosable
        from the config flow form itself, not just the logs.
        """
        hass = _hass_with_config_dir()
        hass.async_add_executor_job = AsyncMock(
            side_effect=_kubeconfig.KubeconfigNotFound(
                "No kubeconfig file found at '~/.kube/config' (resolved to "
                "'/root/.kube/config'). On Home Assistant OS, Supervised, and "
                "Container installs '~' resolves inside the Home Assistant "
                "container itself."
            )
        )
        flow = self._make_flow(hass)

        data = {
            _const.CONF_ACCESS_MODE: _const.ACCESS_MODE_KUBECONFIG,
            _const.CONF_KUBECONFIG_PATH: "~/.kube/config",
            _const.CONF_NAMESPACE: "",
            _const.CONF_LABEL_SELECTOR: "",
        }

        result = await flow.async_step_user(data)

        assert result["errors"]["base"] == "invalid_kubeconfig_path"
        assert "/root/.kube/config" in result["description_placeholders"]["detail"]

    @pytest.mark.asyncio
    async def test_cannot_connect_leaves_placeholders_empty(self):
        """A non-path error must not carry a stale/irrelevant detail placeholder."""
        hass = _hass_with_config_dir()
        hass.async_add_executor_job = AsyncMock(return_value="/config/kubeconfig")
        flow = self._make_flow(hass)

        mock_client = MagicMock()
        mock_client.async_init = AsyncMock(return_value=None)
        mock_client.async_test_connection = AsyncMock(return_value=False)
        mock_client.async_close = AsyncMock(return_value=None)

        data = {
            _const.CONF_ACCESS_MODE: _const.ACCESS_MODE_KUBECONFIG,
            _const.CONF_KUBECONFIG_PATH: "/config/kubeconfig",
            _const.CONF_NAMESPACE: "",
            _const.CONF_LABEL_SELECTOR: "",
        }

        with patch.object(_config_flow, "FluxKubernetesClient", return_value=mock_client):
            result = await flow.async_step_user(data)

        assert result["errors"]["base"] == "cannot_connect"
        assert result["description_placeholders"] is None


class _Entry:
    """Config entry stand-in for the options flow."""

    def __init__(self, entry_id="e1", unique_id="kubeconfig_/config/kubeconfig_all_", data=None, options=None,
                 loaded=True):
        self.entry_id = entry_id
        self.unique_id = unique_id
        # A loaded entry has the reload listener; a failed setup has none
        self.update_listeners = [object()] if loaded else []
        self.data = data if data is not None else {
            _const.CONF_ACCESS_MODE: _const.ACCESS_MODE_KUBECONFIG,
            _const.CONF_KUBECONFIG_PATH: "/config/kubeconfig",
            _const.CONF_NAMESPACE: "",
            _const.CONF_SCAN_INTERVAL: 60,
            _const.CONF_LABEL_SELECTOR: "",
        }
        self.options = options or {}


class TestOptionsFlow:
    """The options flow changes what an entry watches."""

    def _make_flow(self, entry, others=()):
        hass = MagicMock()
        hass.config_entries.async_get_entry = MagicMock(return_value=entry)
        hass.config_entries.async_entries = MagicMock(return_value=[entry, *others])
        hass.config_entries.async_update_entry = MagicMock()
        flow = _config_flow.FluxCDOptionsFlow()
        flow.hass = hass
        flow.handler = entry.entry_id
        flow.async_show_form = MagicMock(side_effect=lambda **kwargs: kwargs)
        flow.async_create_entry = MagicMock(side_effect=lambda **kwargs: kwargs)
        flow.async_abort = MagicMock(side_effect=lambda **kwargs: {"type": "abort", **kwargs})
        return flow

    @staticmethod
    def _client(selector_ok=True, exc=None):
        mock_client = MagicMock()
        if exc is not None:
            mock_client.async_check_label_selector = AsyncMock(side_effect=exc)
        else:
            mock_client.async_check_label_selector = AsyncMock(return_value=selector_ok)
        mock_client.async_close = AsyncMock()
        return mock_client

    def test_get_options_flow_takes_no_entry_argument(self):
        flow = _config_flow.ConfigFlow.async_get_options_flow(_Entry())
        assert isinstance(flow, _config_flow.FluxCDOptionsFlow)

    @pytest.mark.asyncio
    async def test_form_shows_current_settings(self):
        entry = _Entry(options={_const.CONF_SCAN_INTERVAL: 300})
        flow = self._make_flow(entry)
        with patch.object(_config_flow, "_options_schema", wraps=_config_flow._options_schema) as schema:
            result = await flow.async_step_init()
        assert result["step_id"] == "init"
        assert result["errors"] == {}
        current = schema.call_args.args[0]
        assert current[_const.CONF_SCAN_INTERVAL] == 300
        assert current[_const.CONF_CONTROLLER_NAMESPACE] == "flux-system"

    @pytest.mark.asyncio
    async def test_save_without_scope_change_keeps_unique_id(self):
        entry = _Entry()
        flow = self._make_flow(entry)
        with patch.object(_config_flow, "FluxKubernetesClient") as client_cls:
            result = await flow.async_step_init({_const.CONF_SCAN_INTERVAL: 30})
        client_cls.assert_not_called()  # no selector to check
        options = {
            _const.CONF_SCAN_INTERVAL: 30,
            _const.CONF_NAMESPACE: "",
            _const.CONF_LABEL_SELECTOR: "",
            _const.CONF_CONTROLLER_NAMESPACE: "flux-system",
        }
        flow.hass.config_entries.async_update_entry.assert_called_once_with(
            entry,
            unique_id=entry.unique_id,
            title="FluxCD (all namespaces)",
            options=options,
        )
        assert result["data"] == options

    @pytest.mark.asyncio
    async def test_scope_change_updates_unique_id_and_title_in_one_update(self):
        entry = _Entry()
        flow = self._make_flow(entry)
        mock_client = self._client()
        with patch.object(_config_flow, "FluxKubernetesClient", return_value=mock_client):
            result = await flow.async_step_init(
                {_const.CONF_NAMESPACE: "apps", _const.CONF_LABEL_SELECTOR: "team=a"}
            )
        flow.hass.config_entries.async_update_entry.assert_called_once()
        kwargs = flow.hass.config_entries.async_update_entry.call_args.kwargs
        assert kwargs["unique_id"] == "kubeconfig_/config/kubeconfig_apps_team=a"
        assert kwargs["title"] == "FluxCD (apps)"
        assert kwargs["options"][_const.CONF_NAMESPACE] == "apps"
        assert result["data"] == kwargs["options"]
        mock_client.async_check_label_selector.assert_awaited_once_with("team=a")
        mock_client.async_close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_collision_with_another_entry(self):
        entry = _Entry()
        other = _Entry(entry_id="e2", unique_id="kubeconfig_/config/kubeconfig_apps_")
        flow = self._make_flow(entry, others=[other])
        result = await flow.async_step_init({_const.CONF_NAMESPACE: "apps"})
        assert result["errors"] == {"base": "already_configured"}
        flow.hass.config_entries.async_update_entry.assert_not_called()

    @pytest.mark.asyncio
    async def test_collision_appearing_during_the_check(self):
        """Another entry taking the unique ID while the selector is checked."""
        entry = _Entry()
        flow = self._make_flow(entry)
        other = _Entry(entry_id="e2", unique_id="kubeconfig_/config/kubeconfig_apps_team=a")

        async def _check(selector):
            flow.hass.config_entries.async_entries.return_value = [entry, other]
            return True

        mock_client = self._client()
        mock_client.async_check_label_selector = AsyncMock(side_effect=_check)
        with patch.object(_config_flow, "FluxKubernetesClient", return_value=mock_client):
            result = await flow.async_step_init(
                {_const.CONF_NAMESPACE: "apps", _const.CONF_LABEL_SELECTOR: "team=a"}
            )
        assert result["errors"] == {"base": "already_configured"}
        flow.hass.config_entries.async_update_entry.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("user_input", "error"),
        [
            ({_const.CONF_NAMESPACE: "Apps"}, "invalid_namespace"),
            ({_const.CONF_CONTROLLER_NAMESPACE: "flux_system"}, "invalid_controller_namespace"),
        ],
    )
    async def test_invalid_namespaces(self, user_input, error):
        flow = self._make_flow(_Entry())
        result = await flow.async_step_init(user_input)
        assert result["errors"] == {"base": error}
        flow.hass.config_entries.async_update_entry.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("value", ["", "   "])
    async def test_blank_controller_namespace_is_an_error(self, value):
        flow = self._make_flow(_Entry())
        result = await flow.async_step_init({_const.CONF_CONTROLLER_NAMESPACE: value})
        assert result["errors"] == {"base": "invalid_controller_namespace"}
        flow.hass.config_entries.async_update_entry.assert_not_called()

    @pytest.mark.asyncio
    async def test_spaces_are_trimmed(self):
        flow = self._make_flow(_Entry())
        with patch.object(_config_flow, "FluxKubernetesClient", return_value=self._client()):
            result = await flow.async_step_init(
                {_const.CONF_NAMESPACE: " apps ", _const.CONF_LABEL_SELECTOR: " team=a ",
                 _const.CONF_CONTROLLER_NAMESPACE: " flux-system "}
            )
        assert result["data"][_const.CONF_NAMESPACE] == "apps"
        assert result["data"][_const.CONF_LABEL_SELECTOR] == "team=a"
        kwargs = flow.hass.config_entries.async_update_entry.call_args.kwargs
        assert kwargs["unique_id"] == "kubeconfig_/config/kubeconfig_apps_team=a"

    @pytest.mark.asyncio
    async def test_collision_with_an_older_entry_saved_with_spaces(self):
        entry = _Entry()
        other_data = {**_Entry().data, _const.CONF_NAMESPACE: " apps "}
        other = _Entry(entry_id="e2", unique_id="kubeconfig_/config/kubeconfig_ apps _", data=other_data)
        flow = self._make_flow(entry, others=[other])
        result = await flow.async_step_init({_const.CONF_NAMESPACE: "apps"})
        assert result["errors"] == {"base": "already_configured"}

    @pytest.mark.asyncio
    async def test_entry_removed_before_the_form(self):
        flow = self._make_flow(_Entry())
        flow.hass.config_entries.async_get_entry.return_value = None
        result = await flow.async_step_init()
        assert result == {"type": "abort", "reason": "entry_removed"}

    @pytest.mark.asyncio
    async def test_entry_removed_during_the_check(self):
        entry = _Entry()
        flow = self._make_flow(entry)

        async def _check(selector):
            flow.hass.config_entries.async_get_entry.return_value = None
            return True

        mock_client = self._client()
        mock_client.async_check_label_selector = AsyncMock(side_effect=_check)
        with patch.object(_config_flow, "FluxKubernetesClient", return_value=mock_client):
            result = await flow.async_step_init({_const.CONF_LABEL_SELECTOR: "app=a"})
        assert result == {"type": "abort", "reason": "entry_removed"}
        flow.hass.config_entries.async_update_entry.assert_not_called()
        mock_client.async_close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_loaded_entry_reloads_through_its_listener_only(self):
        flow = self._make_flow(_Entry(loaded=True))
        await flow.async_step_init({_const.CONF_SCAN_INTERVAL: 30})
        flow.hass.config_entries.async_schedule_reload.assert_not_called()

    @pytest.mark.asyncio
    async def test_failed_entry_is_set_up_again_after_saving(self):
        entry = _Entry(loaded=False)
        flow = self._make_flow(entry)
        await flow.async_step_init({_const.CONF_SCAN_INTERVAL: 30})
        flow.hass.config_entries.async_schedule_reload.assert_called_once_with("e1")

    @pytest.mark.asyncio
    async def test_rejected_label_selector(self):
        flow = self._make_flow(_Entry())
        mock_client = self._client(selector_ok=False)
        with patch.object(_config_flow, "FluxKubernetesClient", return_value=mock_client):
            result = await flow.async_step_init({_const.CONF_LABEL_SELECTOR: "app in (a"})
        assert result["errors"] == {"base": "invalid_label_selector"}
        mock_client.async_close.assert_awaited_once()
        flow.hass.config_entries.async_update_entry.assert_not_called()

    @pytest.mark.asyncio
    async def test_selector_check_cannot_connect(self):
        flow = self._make_flow(_Entry())
        mock_client = self._client(exc=OSError("unreachable"))
        with patch.object(_config_flow, "FluxKubernetesClient", return_value=mock_client):
            result = await flow.async_step_init({_const.CONF_LABEL_SELECTOR: "app=a"})
        assert result["errors"] == {"base": "cannot_connect"}
        mock_client.async_close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_controller_namespace_change_rechecks_selector_there(self):
        entry = _Entry(options={_const.CONF_LABEL_SELECTOR: "app=a"})
        flow = self._make_flow(entry)
        mock_client = self._client()
        with patch.object(_config_flow, "FluxKubernetesClient", return_value=mock_client) as client_cls:
            await flow.async_step_init({_const.CONF_CONTROLLER_NAMESPACE: "flux-ops"})
        assert client_cls.call_args.kwargs["controller_namespace"] == "flux-ops"
        mock_client.async_check_label_selector.assert_awaited_once_with("app=a")


class TestUserStepSettings:
    """The first setup form cleans up and checks the settings like the options flow."""

    def _flow(self, entries=()):
        hass = _hass_with_config_dir()
        hass.config_entries = MagicMock()
        hass.config_entries.async_entries = MagicMock(return_value=list(entries))
        flow = TestAsyncStepUser()._make_flow(hass)
        flow.async_abort = MagicMock(side_effect=lambda **kwargs: {"type": "abort", **kwargs})
        return flow

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("field", "value", "error"),
        [
            (_const.CONF_CONTROLLER_NAMESPACE, "Flux", "invalid_controller_namespace"),
            (_const.CONF_CONTROLLER_NAMESPACE, " ", "invalid_controller_namespace"),
            (_const.CONF_NAMESPACE, "my_apps", "invalid_namespace"),
        ],
    )
    async def test_invalid_namespaces(self, field, value, error):
        flow = self._flow()
        result = await flow.async_step_user(
            {_const.CONF_ACCESS_MODE: _const.ACCESS_MODE_IN_CLUSTER, field: value}
        )
        assert result["errors"] == {"base": error}

    @pytest.mark.asyncio
    async def test_settings_are_trimmed_before_unique_id_and_storage(self):
        flow = self._flow()
        with patch.object(_config_flow, "validate_input", AsyncMock(return_value={"title": "FluxCD (apps)"})):
            result = await flow.async_step_user(
                {
                    _const.CONF_ACCESS_MODE: _const.ACCESS_MODE_IN_CLUSTER,
                    _const.CONF_NAMESPACE: " apps ",
                    _const.CONF_LABEL_SELECTOR: " team=a ",
                    _const.CONF_CONTROLLER_NAMESPACE: "flux-system",
                }
            )
        flow.async_set_unique_id.assert_awaited_once_with("in_cluster__apps_team=a")
        assert result["data"][_const.CONF_NAMESPACE] == "apps"
        assert result["data"][_const.CONF_LABEL_SELECTOR] == "team=a"

    @pytest.mark.asyncio
    async def test_older_entry_with_spaces_counts_as_configured(self):
        older = _Entry(
            entry_id="old",
            unique_id="in_cluster__ apps _",
            data={_const.CONF_ACCESS_MODE: _const.ACCESS_MODE_IN_CLUSTER, _const.CONF_NAMESPACE: " apps "},
        )
        flow = self._flow(entries=[older])
        with patch.object(_config_flow, "validate_input", AsyncMock(return_value={"title": "FluxCD (apps)"})):
            result = await flow.async_step_user(
                {_const.CONF_ACCESS_MODE: _const.ACCESS_MODE_IN_CLUSTER, _const.CONF_NAMESPACE: "apps"}
            )
        assert result == {"type": "abort", "reason": "already_configured"}
