"""Settings of a config entry: what to watch and how often.

The connection (access mode and kubeconfig path) is fixed when the entry is
created and lives in ``entry.data``.  The settings below can be changed later
in the options flow; ``entry.options`` wins over ``entry.data``, which holds
the values chosen when the entry was created.

Kept free of Home Assistant imports so it can be tested on its own.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .const import (
    CONF_CONTROLLER_NAMESPACE,
    CONF_LABEL_SELECTOR,
    CONF_NAMESPACE,
    CONF_SCAN_INTERVAL,
    DEFAULT_CONTROLLER_NAMESPACE,
    DEFAULT_LABEL_SELECTOR,
    DEFAULT_NAMESPACE,
    DEFAULT_SCAN_INTERVAL,
)

# Settings the options flow can change, with their defaults
OPTION_DEFAULTS: dict[str, Any] = {
    CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
    CONF_NAMESPACE: DEFAULT_NAMESPACE,
    CONF_LABEL_SELECTOR: DEFAULT_LABEL_SELECTOR,
    CONF_CONTROLLER_NAMESPACE: DEFAULT_CONTROLLER_NAMESPACE,
}

# A Kubernetes namespace name is an RFC 1123 label
_NAMESPACE_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")


def entry_settings(data: Mapping[str, Any], options: Mapping[str, Any]) -> dict[str, Any]:
    """Return the watch settings: defaults, then entry data, then options."""
    settings = dict(OPTION_DEFAULTS)
    for key in OPTION_DEFAULTS:
        if key in data and data[key] is not None:
            settings[key] = data[key]
        if key in options and options[key] is not None:
            settings[key] = options[key]
    # A blank controller namespace would mean "nowhere"; fall back to the default
    settings[CONF_CONTROLLER_NAMESPACE] = (
        str(settings[CONF_CONTROLLER_NAMESPACE]).strip() or DEFAULT_CONTROLLER_NAMESPACE
    )
    settings[CONF_NAMESPACE] = str(settings[CONF_NAMESPACE]).strip()
    settings[CONF_LABEL_SELECTOR] = str(settings[CONF_LABEL_SELECTOR]).strip()
    return settings


def is_valid_namespace(namespace: str) -> bool:
    """Return True if the text is a valid Kubernetes namespace name."""
    return bool(_NAMESPACE_RE.match(namespace))


def entry_unique_id(
    access_mode: str, kubeconfig_path: str, namespace: str, label_selector: str
) -> str:
    """Return the config entry unique ID (same format since the first release)."""
    return f"{access_mode}_{kubeconfig_path}_{namespace or 'all'}_{label_selector}"


def entry_title(namespace: str) -> str:
    """Return the config entry title for a watched namespace."""
    return f"FluxCD ({namespace or 'all namespaces'})"
