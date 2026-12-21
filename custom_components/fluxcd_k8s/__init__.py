"""The FluxCD integration."""

from __future__ import annotations

import logging

import homeassistant.helpers.config_validation as cv
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from .api import FluxKubernetesClient
from .const import (
    CONF_ACCESS_MODE,
    CONF_CONTROLLER_NAMESPACE,
    CONF_KUBECONFIG_PATH,
    CONF_LABEL_SELECTOR,
    CONF_NAMESPACE,
    CONF_SCAN_INTERVAL,
    DOMAIN,
    FLUX_RESOURCES,
)
from .coordinator import FluxCDCoordinator
from .kubeconfig import KubeconfigNotFound
from .settings import entry_settings
from .stale import check_manual_removal

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type FluxConfigEntry = ConfigEntry[FluxCDCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: FluxConfigEntry) -> bool:
    """Set up FluxCD from a config entry."""
    _LOGGER.debug("Setting up %s integration", DOMAIN)

    settings = entry_settings(entry.data, entry.options)

    # Create the Kubernetes API client
    k8s_client = FluxKubernetesClient(
        hass=hass,
        access_mode=entry.data[CONF_ACCESS_MODE],
        kubeconfig_path=entry.data.get(CONF_KUBECONFIG_PATH, ""),
        namespace=settings[CONF_NAMESPACE],
        label_selector=settings[CONF_LABEL_SELECTOR],
        controller_namespace=settings[CONF_CONTROLLER_NAMESPACE],
    )

    try:
        await k8s_client.async_init()
    except KubeconfigNotFound as err:
        # Not transient: retrying on a backoff will never find a file that is
        # not there. Surface it as a config error the user can act on.
        await k8s_client.async_close()
        raise ConfigEntryError(str(err)) from err
    except Exception as err:
        await k8s_client.async_close()
        raise ConfigEntryNotReady(
            f"Failed to initialize Kubernetes client: {err}"
        ) from err

    # Create the data update coordinator
    coordinator = FluxCDCoordinator(
        hass, entry, k8s_client, settings[CONF_SCAN_INTERVAL]
    )

    # Fetch initial data to verify the connection works
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await k8s_client.async_close()
        raise

    try:
        # Platforms and diagnostics reach the coordinator through the entry
        entry.runtime_data = coordinator

        device_reg = dr.async_get(hass)

        # ------------------------------------------------------------------
        # Cleanup: remove stale devices left by older versions of this
        # integration.  HA does not remove devices automatically on reload,
        # so orphaned entries accumulate across upgrades unless we explicitly
        # delete them here.
        #
        # Removed by this and older code revisions:
        #   • Hub device          identifiers={(DOMAIN, entry.entry_id)}
        #   • Category devices    identifiers={(DOMAIN, f"{entry_id}_Sources")}
        #                         identifiers={(DOMAIN, f"{entry_id}_Deployments")}
        #   • Kind devices        identifiers={(DOMAIN, f"{entry_id}_{kind}")}
        #     (all kinds — previously used as navigation nodes, now removed so
        #      individual resource devices appear at the top level)
        # ------------------------------------------------------------------
        _stale_identifiers: list[frozenset] = [
            frozenset({(DOMAIN, entry.entry_id)}),               # hub
            frozenset({(DOMAIN, f"{entry.entry_id}_Sources")}),  # category
            frozenset({(DOMAIN, f"{entry.entry_id}_Deployments")}),
        ]
        # Also remove all kind devices (current and future kinds)
        for flux_crd in FLUX_RESOURCES:
            _stale_identifiers.append(
                frozenset({(DOMAIN, f"{entry.entry_id}_{flux_crd['kind']}")})
            )
        for _idf in _stale_identifiers:
            _dev = device_reg.async_get_device(identifiers=_idf)
            if _dev is not None:
                device_reg.async_remove_device(_dev.id)

        # Reload when the options flow saves new settings.  An update listener
        # (rather than OptionsFlowWithReload) works on every supported HA version.
        entry.async_on_unload(entry.add_update_listener(_async_reload_entry))

        # Set up all platforms for this integration
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        # Anything failing after the first refresh leaves the entry not
        # loaded, so async_unload_entry will not run: close the client here.
        await k8s_client.async_close()
        raise

    return True


async def _async_reload_entry(hass: HomeAssistant, entry: FluxConfigEntry) -> None:
    """Reload the entry after its options changed."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: FluxConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow deleting a device by hand unless its resource is still listed.

    A device whose resource is in the latest poll would only come back, so
    deleting it is refused.  Anything else may go: if the resource does still
    exist (say its kind could not be read), the device returns on a later poll.
    """
    coordinator = getattr(entry, "runtime_data", None)
    allowed, key = check_manual_removal(
        entry.entry_id,
        device_entry.identifiers,
        coordinator.data if coordinator is not None else None,
    )
    if allowed and key is not None and coordinator is not None:
        coordinator.removed_keys.add(key)
    return allowed


async def async_unload_entry(hass: HomeAssistant, entry: FluxConfigEntry) -> bool:
    """Unload a config entry."""
    _LOGGER.debug("Unloading %s integration", DOMAIN)

    # Unload all platforms
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    # Close the Kubernetes client
    if unload_ok:
        await entry.runtime_data.k8s_client.async_close()

    return unload_ok
