"""Config flow for FluxCD integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.exceptions import HomeAssistantError

from .api import FluxKubernetesClient
from .const import (
    ACCESS_MODE_IN_CLUSTER,
    ACCESS_MODE_KUBECONFIG,
    CONF_ACCESS_MODE,
    CONF_CONTROLLER_NAMESPACE,
    CONF_KUBECONFIG_PATH,
    CONF_LABEL_SELECTOR,
    CONF_NAMESPACE,
    CONF_SCAN_INTERVAL,
    DEFAULT_CONTROLLER_NAMESPACE,
    DEFAULT_NAMESPACE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .kubeconfig import (
    KubeconfigNotFound,
    get_search_dirs_for_hass,
    require_kubeconfig_path,
)
from .settings import (
    OPTION_DEFAULTS,
    entry_settings,
    entry_title,
    entry_unique_id,
    is_valid_namespace,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ACCESS_MODE, default=ACCESS_MODE_KUBECONFIG): vol.In(
            {
                ACCESS_MODE_IN_CLUSTER: "In-Cluster",
                ACCESS_MODE_KUBECONFIG: "Kubeconfig File",
            }
        ),
        vol.Optional(CONF_KUBECONFIG_PATH, default=""): str,
        vol.Optional(CONF_NAMESPACE, default=DEFAULT_NAMESPACE): str,
        vol.Optional(
            CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
        ): vol.All(vol.Coerce(int), vol.Range(min=10, max=3600)),
        vol.Optional(CONF_LABEL_SELECTOR, default=""): str,
        vol.Optional(
            CONF_CONTROLLER_NAMESPACE, default=DEFAULT_CONTROLLER_NAMESPACE
        ): str,
    }
)


def _options_schema(current: dict[str, Any]) -> vol.Schema:
    """Return the options form, prefilled with the current settings."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_SCAN_INTERVAL, default=current[CONF_SCAN_INTERVAL]
            ): vol.All(vol.Coerce(int), vol.Range(min=10, max=3600)),
            vol.Optional(CONF_NAMESPACE, default=current[CONF_NAMESPACE]): str,
            vol.Optional(
                CONF_LABEL_SELECTOR, default=current[CONF_LABEL_SELECTOR]
            ): str,
            vol.Optional(
                CONF_CONTROLLER_NAMESPACE,
                default=current[CONF_CONTROLLER_NAMESPACE],
            ): str,
        }
    )


def _namespace_error(settings: dict[str, Any]) -> str | None:
    """Return the form error for the namespaces in cleaned-up settings."""
    namespace = settings.get(CONF_NAMESPACE, "")
    if namespace and not is_valid_namespace(namespace):
        return "invalid_namespace"
    if not is_valid_namespace(settings.get(CONF_CONTROLLER_NAMESPACE, "")):
        return "invalid_controller_namespace"  # blank is an error too
    return None


def _entry_scope_id(entry: config_entries.ConfigEntry) -> str:
    """Return the unique ID an entry would get from its cleaned-up settings."""
    settings = entry_settings(entry.data, entry.options)
    return entry_unique_id(
        entry.data.get(CONF_ACCESS_MODE, ""),
        entry.data.get(CONF_KUBECONFIG_PATH, ""),
        settings[CONF_NAMESPACE],
        settings[CONF_LABEL_SELECTOR],
    )


def _scope_taken(
    hass: HomeAssistant, unique_id: str, exclude_entry_id: str | None
) -> bool:
    """Return True if another entry already watches this scope.

    Compares both the stored unique ID and the one the entry's cleaned-up
    settings give, so older entries saved with stray spaces still count.
    """
    return any(
        other.entry_id != exclude_entry_id
        and (other.unique_id == unique_id or _entry_scope_id(other) == unique_id)
        for other in hass.config_entries.async_entries(DOMAIN)
    )


async def validate_input(
    hass: HomeAssistant, data: dict[str, Any]
) -> dict[str, Any]:
    """Validate the user input by testing the Kubernetes connection.

    Creates a temporary client and attempts to connect to the cluster.
    Raises CannotConnect if the connection test fails.
    """
    access_mode = data[CONF_ACCESS_MODE]
    kubeconfig_path = data.get(CONF_KUBECONFIG_PATH, "")

    # Resolve the kubeconfig location before attempting to connect. The path may
    # use ~ or environment variables, point at a directory, or be left empty —
    # in which case the well-known locations are searched. require_kubeconfig_path
    # raises with a message naming exactly what was tried, which is carried
    # through to the form so the user isn't left guessing why '~' didn't work.
    if access_mode == ACCESS_MODE_KUBECONFIG:
        try:
            resolved_path = await hass.async_add_executor_job(
                require_kubeconfig_path,
                kubeconfig_path,
                get_search_dirs_for_hass(hass),
            )
        except KubeconfigNotFound as err:
            raise InvalidKubeconfigPath(str(err)) from err
        _LOGGER.debug("Resolved kubeconfig path to %s", resolved_path)

    k8s_client = FluxKubernetesClient(
        hass=hass,
        access_mode=access_mode,
        kubeconfig_path=kubeconfig_path,
        namespace=data.get(CONF_NAMESPACE, DEFAULT_NAMESPACE),
        label_selector=data.get(CONF_LABEL_SELECTOR, ""),
        controller_namespace=data.get(
            CONF_CONTROLLER_NAMESPACE, DEFAULT_CONTROLLER_NAMESPACE
        ),
    )

    try:
        await k8s_client.async_init()
        if not await k8s_client.async_test_connection():
            raise CannotConnect
    except CannotConnect:
        raise
    except KubeconfigNotFound as err:
        # The file disappeared between the check above and the load, or it
        # turned out to be unreadable — report it as a path problem so the
        # user sees the actionable message instead of "cannot connect".
        _LOGGER.debug("Kubeconfig became unusable during validation: %s", err)
        raise InvalidKubeconfigPath(str(err)) from err
    except Exception as err:
        _LOGGER.exception("Unexpected error during connection test")
        raise CannotConnect from err
    finally:
        await k8s_client.async_close()

    # Generate a title based on the namespace
    return {"title": entry_title(data.get(CONF_NAMESPACE, DEFAULT_NAMESPACE))}


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for FluxCD."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        description_placeholders: dict[str, str] = {}

        if user_input is not None:
            # Same clean-up and checks as the options flow, so the stored
            # settings, the title and the unique ID all agree.
            user_input = {
                **user_input,
                CONF_NAMESPACE: str(user_input.get(CONF_NAMESPACE, DEFAULT_NAMESPACE)).strip(),
                CONF_LABEL_SELECTOR: str(user_input.get(CONF_LABEL_SELECTOR, "")).strip(),
                CONF_CONTROLLER_NAMESPACE: str(
                    user_input.get(CONF_CONTROLLER_NAMESPACE, DEFAULT_CONTROLLER_NAMESPACE)
                ).strip(),
            }
            namespace_error = _namespace_error(user_input)
            if namespace_error:
                return self.async_show_form(
                    step_id="user",
                    data_schema=STEP_USER_DATA_SCHEMA,
                    errors={"base": namespace_error},
                )
            try:
                info = await validate_input(self.hass, user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidKubeconfigPath as err:
                errors["base"] = "invalid_kubeconfig_path"
                if err.args:
                    description_placeholders["detail"] = str(err)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                # Create a unique ID incorporating access mode, kubeconfig path,
                # namespace, and label selector to allow multiple configurations
                unique_id = entry_unique_id(
                    user_input[CONF_ACCESS_MODE],
                    user_input.get(CONF_KUBECONFIG_PATH, ""),
                    user_input.get(CONF_NAMESPACE, DEFAULT_NAMESPACE),
                    user_input.get(CONF_LABEL_SELECTOR, ""),
                )
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                # Entries made before settings were cleaned up may store the
                # same scope under a slightly different unique ID
                if _scope_taken(self.hass, unique_id, exclude_entry_id=None):
                    return self.async_abort(reason="already_configured")

                return self.async_create_entry(
                    title=info["title"], data=user_input
                )

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
            description_placeholders=description_placeholders or None,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> FluxCDOptionsFlow:
        """Return the options flow (scan interval, namespaces, label selector)."""
        return FluxCDOptionsFlow()


class FluxCDOptionsFlow(config_entries.OptionsFlow):
    """Change what an entry watches without removing and re-adding it.

    The entry is looked up through ``self.handler`` (the entry ID), which
    works on every supported HA version; ``self.config_entry`` only exists as
    a property on newer releases.  Saving reloads the entry through the update
    listener set up in ``async_setup_entry``.
    """

    def _entry(self) -> config_entries.ConfigEntry | None:
        """Return the entry, or None if it was removed while the form was open."""
        return self.hass.config_entries.async_get_entry(self.handler)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show and save the settings form."""
        entry = self._entry()
        if entry is None:
            return self.async_abort(reason="entry_removed")
        current = entry_settings(entry.data, entry.options)
        errors: dict[str, str] = {}

        if user_input is not None:
            submitted = {
                key: (str(value).strip() if isinstance(value, str) else value)
                for key, value in user_input.items()
            }
            new = {**current, **submitted}
            errors = await self._async_validate(entry, current, new)
            # The cluster check awaited: the entry may be gone by now
            entry = self._entry()
            if entry is None:
                return self.async_abort(reason="entry_removed")
            if not errors:
                unique_id = entry.unique_id
                if (
                    new[CONF_NAMESPACE] != current[CONF_NAMESPACE]
                    or new[CONF_LABEL_SELECTOR] != current[CONF_LABEL_SELECTOR]
                ):
                    unique_id = entry_unique_id(
                        entry.data[CONF_ACCESS_MODE],
                        entry.data.get(CONF_KUBECONFIG_PATH, ""),
                        new[CONF_NAMESPACE],
                        new[CONF_LABEL_SELECTOR],
                    )
                    # Checked again right before saving: the validation above
                    # awaited the cluster, and another flow may have run.
                    if self._unique_id_taken(entry, unique_id):
                        errors["base"] = "already_configured"
                if not errors:
                    options = {key: new[key] for key in OPTION_DEFAULTS}
                    # One update with everything, so the update listener
                    # reloads once, with the new settings.  The flow result
                    # below saves the same options, which changes nothing.
                    self.hass.config_entries.async_update_entry(
                        entry,
                        unique_id=unique_id,
                        title=entry_title(new[CONF_NAMESPACE]),
                        options=options,
                    )
                    if not entry.update_listeners:
                        # Setup failed earlier, so the reload listener was
                        # never registered: try again with the new settings.
                        self.hass.config_entries.async_schedule_reload(entry.entry_id)
                    return self.async_create_entry(title="", data=options)
            current = new

        return self.async_show_form(
            step_id="init",
            data_schema=_options_schema(current),
            errors=errors,
        )

    def _unique_id_taken(self, entry: config_entries.ConfigEntry, unique_id: str) -> bool:
        """Return True if another entry of this integration watches this scope."""
        return _scope_taken(self.hass, unique_id, exclude_entry_id=entry.entry_id)

    async def _async_validate(
        self,
        entry: config_entries.ConfigEntry,
        current: dict[str, Any],
        new: dict[str, Any],
    ) -> dict[str, str]:
        """Check the new settings; return form errors (empty when valid)."""
        namespace_error = _namespace_error(new)
        if namespace_error:
            return {"base": namespace_error}
        if (
            new[CONF_NAMESPACE] != current[CONF_NAMESPACE]
            or new[CONF_LABEL_SELECTOR] != current[CONF_LABEL_SELECTOR]
        ) and self._unique_id_taken(
            entry,
            entry_unique_id(
                entry.data[CONF_ACCESS_MODE],
                entry.data.get(CONF_KUBECONFIG_PATH, ""),
                new[CONF_NAMESPACE],
                new[CONF_LABEL_SELECTOR],
            ),
        ):
            return {"base": "already_configured"}
        if not new[CONF_LABEL_SELECTOR] or (
            new[CONF_LABEL_SELECTOR] == current[CONF_LABEL_SELECTOR]
            and new[CONF_CONTROLLER_NAMESPACE] == current[CONF_CONTROLLER_NAMESPACE]
        ):
            return {}

        # Ask the API server whether it accepts the selector, through a
        # short-lived client on the entry's own connection.
        k8s_client = FluxKubernetesClient(
            hass=self.hass,
            access_mode=entry.data[CONF_ACCESS_MODE],
            kubeconfig_path=entry.data.get(CONF_KUBECONFIG_PATH, ""),
            namespace=new[CONF_NAMESPACE],
            label_selector=new[CONF_LABEL_SELECTOR],
            controller_namespace=new[CONF_CONTROLLER_NAMESPACE],
        )
        try:
            if not await k8s_client.async_check_label_selector(
                new[CONF_LABEL_SELECTOR]
            ):
                return {"base": "invalid_label_selector"}
        except Exception:  # pylint: disable=broad-except
            _LOGGER.debug("Could not check the label selector", exc_info=True)
            return {"base": "cannot_connect"}
        finally:
            await k8s_client.async_close()
        return {}


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect to the Kubernetes cluster."""


class InvalidKubeconfigPath(HomeAssistantError):
    """Error to indicate the kubeconfig path is invalid."""
