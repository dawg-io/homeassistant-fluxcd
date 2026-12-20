"""Find devices whose Kubernetes resource was deleted.

Each FluxCD resource is one device, identified by
``(DOMAIN, "{entry_id}_{kind}_{namespace}_{name}")``.  Kubernetes names and
namespaces cannot contain ``_`` and kinds have none, so the identifier splits
back into (kind, namespace, name) exactly.

A device is removed only on evidence: its kind must have been read completely
(see FluxKubernetesClient.complete_kinds) on STALE_POLLS polls that all lacked
its resource, with no poll in between that showed it.  A poll that could not
read the kind completely neither counts nor resets.

Kept free of Home Assistant imports so it can be tested on its own.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .const import DOMAIN, FLUX_RESOURCES

# Complete polls in a row without a resource before its device is removed
# (TJ, 2026-12-20: about three minutes at the default interval, so a resource
# that Flux deletes and recreates keeps its device).
STALE_POLLS = 3

# Kinds whose devices this integration creates
TRACKED_KINDS: frozenset[str] = frozenset(
    {crd["kind"] for crd in FLUX_RESOURCES} | {"ControllerComponent"}
)

ResourceKey = tuple[str, str, str]  # (kind, namespace, name)


@dataclass(frozen=True)
class DeviceRef:
    """What the tracker needs to know about a device registry entry."""

    id: str
    identifiers: frozenset[tuple[str, str]]
    config_entries: frozenset[str]


def device_config_entries(device: Any) -> frozenset[str]:
    """Return the config entries a device belongs to, on old and new HA.

    Newer Home Assistant gives a device one ``config_entry_id`` and keeps
    ``config_entries`` only as a deprecated shim (it logs, and goes away in
    2027.10); older releases only have ``config_entries``.
    """
    entry_id = getattr(device, "config_entry_id", None)
    if isinstance(entry_id, str) and not getattr(device, "is_composite_device", False):
        return frozenset({entry_id})
    return frozenset(device.config_entries)


def resource_key(entry_id: str, identifiers: Iterable[tuple[str, str]]) -> ResourceKey | None:
    """Return (kind, namespace, name) for one of our resource devices, else None."""
    prefix = f"{entry_id}_"
    for domain, ident in identifiers:
        if domain != DOMAIN or not ident.startswith(prefix):
            continue
        parts = ident[len(prefix):].split("_", 2)
        if len(parts) == 3 and parts[0] in TRACKED_KINDS and all(parts):
            return parts[0], parts[1], parts[2]
    return None


def check_manual_removal(
    entry_id: str,
    identifiers: Iterable[tuple[str, str]],
    data: dict[str, list] | None,
) -> tuple[bool, ResourceKey | None]:
    """Decide whether the user may delete a device by hand.

    Refused only while the device's resource is in the latest poll (it would
    come straight back).  Anything else may go: if the resource does still
    exist, for example because its kind could not be read, the device returns
    on a later poll.  Returns (allowed, resource key or None).
    """
    key = resource_key(entry_id, identifiers)
    if key is None:
        return True, None
    kind, namespace, name = key
    for res in (data or {}).get(kind, []):
        if res.namespace == namespace and res.name == name:
            return False, key
    return True, key


class StaleDeviceTracker:
    """Count, per resource, the complete polls that did not return it."""

    def __init__(self, entry_id: str, polls: int = STALE_POLLS) -> None:
        """Initialize the tracker for one config entry."""
        self._entry_id = entry_id
        self._polls = polls
        self._missing: dict[ResourceKey, int] = {}

    def devices_to_remove(
        self,
        devices: Iterable[DeviceRef],
        present: set[ResourceKey],
        complete_kinds: frozenset[str],
    ) -> list[tuple[str, ResourceKey]]:
        """Update the counts after a successful poll.

        Returns (device_id, key) for each device whose resource has now been
        missing from STALE_POLLS complete polls.  Only devices that belong to
        this config entry alone are returned.
        """
        to_remove: list[tuple[str, ResourceKey]] = []
        seen: set[ResourceKey] = set()
        for device in devices:
            key = resource_key(self._entry_id, device.identifiers)
            if key is None:
                continue  # not a resource device (or an older layout)
            seen.add(key)
            if key in present:
                self._missing.pop(key, None)
                continue
            if key[0] not in complete_kinds:
                continue  # no evidence either way this poll
            count = self._missing.get(key, 0) + 1
            if count < self._polls:
                self._missing[key] = count
                continue
            self._missing.pop(key, None)
            if device.config_entries == frozenset({self._entry_id}):
                to_remove.append((device.id, key))
        # Forget counts for devices that are gone (removed by hand, say)
        for key in list(self._missing):
            if key not in seen:
                del self._missing[key]
        return to_remove

    def missing_count(self, key: ResourceKey) -> int:
        """Return how many complete polls in a row lacked the resource."""
        return self._missing.get(key, 0)
