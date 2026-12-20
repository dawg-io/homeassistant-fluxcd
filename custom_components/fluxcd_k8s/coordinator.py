"""Data update coordinator for FluxCD resources."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .api import FluxKubernetesClient
from .const import DOMAIN
from .models import FluxResource
from .stale import DeviceRef, ResourceKey, StaleDeviceTracker, device_config_entries

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)


class FluxCDCoordinator(DataUpdateCoordinator[dict[str, list[FluxResource]]]):
    """Coordinator to manage fetching FluxCD resources from Kubernetes.

    Polls all four FluxCD resource kinds on a configurable interval and
    stores them as a dict keyed by resource kind.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        k8s_client: FluxKubernetesClient,
        scan_interval: int,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
        )
        self.entry = entry
        self.k8s_client = k8s_client
        self._stale = StaleDeviceTracker(entry.entry_id)
        # Resources whose device was removed (automatically or by the user)
        # since the sensor platform last looked; it forgets their entities so
        # they are added again if the resource comes back.
        self.removed_keys: set[ResourceKey] = set()

    async def _async_update_data(self) -> dict[str, list[FluxResource]]:
        """Fetch all FluxCD resources from the Kubernetes cluster.

        Returns a dict keyed by resource kind (e.g. 'GitRepository') with
        lists of FluxResource objects as values.
        """
        try:
            resources = await self.k8s_client.async_get_all_flux_resources()
        except Exception as err:
            raise UpdateFailed(
                f"Error fetching FluxCD resources: {err}"
            ) from err

        # Organize resources by kind for easy lookup
        result: dict[str, list[FluxResource]] = {}
        for resource in resources:
            result.setdefault(resource.kind, []).append(resource)

        _LOGGER.debug(
            "Fetched FluxCD resources: %s",
            {k: len(v) for k, v in result.items()},
        )
        self._remove_deleted_resources(result)
        return result

    def _remove_deleted_resources(self, result: dict[str, list[FluxResource]]) -> None:
        """Remove devices whose resource is gone from the cluster.

        Only kinds this poll read completely count, and a device goes only
        after several such polls without its resource (see stale.py).
        Removing the device also removes its entities.
        """
        present: set[ResourceKey] = {
            (res.kind, res.namespace, res.name)
            for resources in result.values()
            for res in resources
        }
        device_reg = dr.async_get(self.hass)
        devices = [
            DeviceRef(
                id=device.id,
                identifiers=frozenset(device.identifiers),
                config_entries=device_config_entries(device),
            )
            for device in dr.async_entries_for_config_entry(
                device_reg, self.entry.entry_id
            )
        ]
        for device_id, key in self._stale.devices_to_remove(
            devices, present, self.k8s_client.complete_kinds
        ):
            _LOGGER.info(
                "%s %s/%s is no longer in the cluster; removing its device",
                *key,
            )
            device_reg.async_remove_device(device_id)
            self.removed_keys.add(key)
