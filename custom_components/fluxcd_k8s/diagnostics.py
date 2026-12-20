"""Diagnostics download for the FluxCD integration.

What is included: the entry's settings (kubeconfig path redacted), versions,
the coordinator's and the client's state, and the parsed data of each
resource (the same fields its entities show, plus its conditions).  Raw
Kubernetes objects, the kubeconfig's contents, tokens and the API server
address are never collected.

Flux messages and some attributes (repository URLs, for example) are free
text, so every string is scrubbed before it is returned: URL user info, URL
query strings, Authorization / Bearer / Basic values and ``token=``-style
pairs are replaced with ``**REDACTED**``.
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from .const import CONF_KUBECONFIG_PATH, DOMAIN
from .models import FluxResource
from .stale import resource_key

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.device_registry import DeviceEntry

    from . import FluxConfigEntry

REDACTED = "**REDACTED**"

# Keys whose values are always replaced, wherever they appear
_REDACT_KEYS = frozenset({CONF_KUBECONFIG_PATH, "webhook_path", "token", "password", "secret"})

_SECRET_WORD = r"[\w.-]*(?:token|passw(?:or)?d|secret|api[_-]?key|access[_-]?key|private[_-]?key|signature|credentials?)"
_SCRUBBERS: list[tuple[re.Pattern[str], str]] = [
    # https://user:pass@host -> https://**REDACTED**@host
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)[^/\s@'\"]+@"), rf"\1{REDACTED}@"),
    # query strings can carry signatures and tokens
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://[^\s?#'\"]+)\?[^\s#'\"]*"), rf"\1?{REDACTED}"),
    # Authorization: <scheme> <value>
    (
        re.compile(r"(?i)\b((?:proxy-)?authorization)\s*[:=]\s*(?:(?:bearer|basic|token)\s+)?[^\s,;'\"]+"),
        rf"\1: {REDACTED}",
    ),
    # bare Bearer/Basic credentials
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), rf"\1 {REDACTED}"),
    # token=..., password: ..., "secret": "..."
    (
        re.compile(rf"(?i)\b({_SECRET_WORD})([\"']?\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;&'\"]+)"),
        rf"\1\2{REDACTED}",
    ),
]


def scrub(text: str) -> str:
    """Replace credentials that may be embedded in free text."""
    for pattern, replacement in _SCRUBBERS:
        text = pattern.sub(replacement, text)
    return text


def sanitize(value: Any) -> Any:
    """Scrub every string in a JSON-like value; redact sensitive keys."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {
            key: (REDACTED if key in _REDACT_KEYS and value[key] not in (None, "") else sanitize(item))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [sanitize(item) for item in value]
    return value


def resource_diagnostics(resource: FluxResource) -> dict[str, Any]:
    """Return the diagnostics block of one resource (not yet sanitized)."""
    return {
        "kind": resource.kind,
        "namespace": resource.namespace,
        "name": resource.name,
        "category": resource.category,
        "state": resource.ready_status,
        "reason": resource.reason,
        "message": resource.message,
        "suspend": resource.suspend,
        "generation": resource.generation,
        "observed_generation": resource.observed_generation,
        "ready_changed_at": resource.reconcile_time,
        "conditions": [asdict(cond) for cond in resource.conditions],
        "attributes": dict(resource.extra_attributes),
        "diagnostic_attributes": dict(resource.diagnostic_attributes),
    }


def build_entry_diagnostics(
    entry: Any, coordinator: Any, integration_version: str | None, library_version: str | None
) -> dict[str, Any]:
    """Assemble the config entry diagnostics (sanitized)."""
    client = coordinator.k8s_client
    now = time.monotonic()
    data: dict[str, list[FluxResource]] = coordinator.data or {}
    counts: dict[str, dict[str, int]] = {}
    for kind, resources in sorted(data.items()):
        per_state: dict[str, int] = {}
        for res in resources:
            per_state[res.ready_status] = per_state.get(res.ready_status, 0) + 1
        counts[kind] = per_state
    last_exception = getattr(coordinator, "last_exception", None)
    update_interval = getattr(coordinator, "update_interval", None)
    result = {
        "entry": {
            "title": entry.title,
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
        "versions": {
            "integration": integration_version,
            "kubernetes_asyncio": library_version,
        },
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "last_exception": repr(last_exception) if last_exception else None,
            "update_interval_seconds": (
                update_interval.total_seconds() if update_interval is not None else None
            ),
        },
        "client": {
            "resolved_api_versions": {
                f"{group}/{plural}": version
                for (group, plural), version in sorted(getattr(client, "_resolved_versions", {}).items())
            },
            "kinds_skipped_as_not_installed": {
                f"{group}/{plural}": round(max(until - now, 0))
                for (group, plural), until in sorted(getattr(client, "_missing_until", {}).items())
            },
            "complete_kinds_last_poll": sorted(getattr(client, "complete_kinds", ()) or ()),
        },
        "resource_counts": counts,
        "resources": [
            resource_diagnostics(res)
            for kind in sorted(data)
            for res in sorted(data[kind], key=lambda r: (r.namespace, r.name))
        ],
    }
    return sanitize(result)


def build_device_diagnostics(entry: Any, coordinator: Any, identifiers: Any) -> dict[str, Any]:
    """Assemble the diagnostics of one resource device (sanitized)."""
    key = resource_key(entry.entry_id, identifiers)
    if key is None:
        return {"resource": None}
    kind, namespace, name = key
    for res in (coordinator.data or {}).get(kind, []):
        if res.namespace == namespace and res.name == name:
            return sanitize({"resource": resource_diagnostics(res)})
    return sanitize(
        {"resource": None, "kind": kind, "namespace": namespace, "name": name, "in_latest_poll": False}
    )


async def _async_versions(hass: HomeAssistant) -> tuple[str | None, str | None]:
    """Return (integration version, kubernetes-asyncio version)."""
    from homeassistant.loader import async_get_integration  # noqa: PLC0415

    from .api import FluxKubernetesClient  # noqa: PLC0415

    integration_version: str | None = None
    try:
        integration = await async_get_integration(hass, DOMAIN)
        integration_version = str(integration.version) if integration.version else None
    except Exception:  # noqa: BLE001 - diagnostics must not fail on this
        integration_version = None
    library_version = await hass.async_add_executor_job(
        FluxKubernetesClient._get_kubernetes_asyncio_version
    )
    return integration_version, library_version


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: FluxConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    integration_version, library_version = await _async_versions(hass)
    return build_entry_diagnostics(
        entry, entry.runtime_data, integration_version, library_version
    )


async def async_get_device_diagnostics(
    hass: HomeAssistant, entry: FluxConfigEntry, device: DeviceEntry
) -> dict[str, Any]:
    """Return diagnostics for one resource device."""
    return build_device_diagnostics(entry, entry.runtime_data, device.identifiers)
