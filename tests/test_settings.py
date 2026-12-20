"""Tests for the entry settings helpers (settings.py)."""

from __future__ import annotations

import pytest

from fluxcd_k8s import settings
from fluxcd_k8s.const import (
    CONF_CONTROLLER_NAMESPACE,
    CONF_LABEL_SELECTOR,
    CONF_NAMESPACE,
    CONF_SCAN_INTERVAL,
)


class TestEntrySettings:
    def test_defaults(self):
        assert settings.entry_settings({}, {}) == {
            CONF_SCAN_INTERVAL: 60,
            CONF_NAMESPACE: "",
            CONF_LABEL_SELECTOR: "",
            CONF_CONTROLLER_NAMESPACE: "flux-system",
        }

    def test_entry_created_before_the_options_flow(self):
        """Old entries have everything in data and no controller namespace."""
        data = {
            "access_mode": "kubeconfig",
            CONF_SCAN_INTERVAL: 120,
            CONF_NAMESPACE: "apps",
            CONF_LABEL_SELECTOR: "team=a",
        }
        result = settings.entry_settings(data, {})
        assert result[CONF_SCAN_INTERVAL] == 120
        assert result[CONF_NAMESPACE] == "apps"
        assert result[CONF_LABEL_SELECTOR] == "team=a"
        assert result[CONF_CONTROLLER_NAMESPACE] == "flux-system"
        assert "access_mode" not in result

    def test_options_win_over_data(self):
        data = {CONF_SCAN_INTERVAL: 120, CONF_NAMESPACE: "apps"}
        options = {CONF_SCAN_INTERVAL: 30, CONF_NAMESPACE: "", CONF_CONTROLLER_NAMESPACE: "flux-ops"}
        result = settings.entry_settings(data, options)
        assert result[CONF_SCAN_INTERVAL] == 30
        assert result[CONF_NAMESPACE] == ""  # all namespaces, chosen later
        assert result[CONF_CONTROLLER_NAMESPACE] == "flux-ops"

    def test_blank_controller_namespace_and_whitespace(self):
        result = settings.entry_settings(
            {CONF_CONTROLLER_NAMESPACE: "  ", CONF_NAMESPACE: " apps ", CONF_LABEL_SELECTOR: " a=b "}, {}
        )
        assert result[CONF_CONTROLLER_NAMESPACE] == "flux-system"
        assert result[CONF_NAMESPACE] == "apps"
        assert result[CONF_LABEL_SELECTOR] == "a=b"


class TestHelpers:
    @pytest.mark.parametrize("name", ["flux-system", "a", "apps-1", "x" * 63])
    def test_valid_namespaces(self, name):
        assert settings.is_valid_namespace(name)

    @pytest.mark.parametrize("name", ["", "Flux", "-a", "a-", "a_b", "a.b", "x" * 64])
    def test_invalid_namespaces(self, name):
        assert not settings.is_valid_namespace(name)

    def test_unique_id_format_is_unchanged(self):
        """Same format the user step has always used, so existing entries match."""
        assert settings.entry_unique_id("kubeconfig", "/config/kubeconfig", "", "") == (
            "kubeconfig_/config/kubeconfig_all_"
        )
        assert settings.entry_unique_id("in_cluster", "", "apps", "team=a") == "in_cluster__apps_team=a"

    def test_title(self):
        assert settings.entry_title("") == "FluxCD (all namespaces)"
        assert settings.entry_title("apps") == "FluxCD (apps)"
