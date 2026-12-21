"""Tests for removing devices of deleted resources (stale.py)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from fluxcd_k8s import stale
from fluxcd_k8s.const import DOMAIN

ENTRY = "01JENTRY"


def _ident(kind, ns, name, entry=ENTRY):
    return frozenset({(DOMAIN, f"{entry}_{kind}_{ns}_{name}")})


def _device(dev_id, kind, ns, name, entries=(ENTRY,)):
    return stale.DeviceRef(id=dev_id, identifiers=_ident(kind, ns, name), config_entries=frozenset(entries))


class TestResourceKey:
    def test_round_trip(self):
        assert stale.resource_key(ENTRY, _ident("GitRepository", "flux-system", "my-repo")) == (
            "GitRepository", "flux-system", "my-repo",
        )

    def test_controller(self):
        assert stale.resource_key(ENTRY, _ident("ControllerComponent", "flux-system", "source-controller")) == (
            "ControllerComponent", "flux-system", "source-controller",
        )

    @pytest.mark.parametrize(
        "identifiers",
        [
            frozenset({(DOMAIN, ENTRY)}),  # old hub device
            frozenset({(DOMAIN, f"{ENTRY}_Sources")}),  # old category device
            frozenset({(DOMAIN, f"{ENTRY}_GitRepository")}),  # old kind device
            frozenset({(DOMAIN, f"{ENTRY}_Unknown_ns_name")}),  # kind we don't make
            frozenset({("other_domain", f"{ENTRY}_GitRepository_ns_name")}),
            frozenset({(DOMAIN, "OTHERENTRY_GitRepository_ns_name")}),
        ],
    )
    def test_not_a_resource_device(self, identifiers):
        assert stale.resource_key(ENTRY, identifiers) is None


class TestTracker:
    KEY = ("Kustomization", "apps", "web")

    def _poll(self, tracker, devices, present=(), complete=("Kustomization",)):
        return tracker.devices_to_remove(devices, set(present), frozenset(complete))

    def test_removed_after_three_complete_polls(self):
        tracker = stale.StaleDeviceTracker(ENTRY)
        devices = [_device("d1", *self.KEY)]
        assert self._poll(tracker, devices) == []
        assert self._poll(tracker, devices) == []
        assert self._poll(tracker, devices) == [("d1", self.KEY)]

    def test_coming_back_resets(self):
        tracker = stale.StaleDeviceTracker(ENTRY)
        devices = [_device("d1", *self.KEY)]
        self._poll(tracker, devices)
        self._poll(tracker, devices)
        self._poll(tracker, devices, present=[self.KEY])
        assert tracker.missing_count(self.KEY) == 0
        assert self._poll(tracker, devices) == []
        assert self._poll(tracker, devices) == []
        assert self._poll(tracker, devices) == [("d1", self.KEY)]

    @pytest.mark.parametrize("complete", [(), ("GitRepository",)])
    def test_incomplete_kind_never_counts(self, complete):
        """Not installed, unreadable, 403, parse failure: no evidence, no removal."""
        tracker = stale.StaleDeviceTracker(ENTRY)
        devices = [_device("d1", *self.KEY)]
        for _ in range(10):
            assert self._poll(tracker, devices, complete=complete) == []
        assert tracker.missing_count(self.KEY) == 0

    def test_incomplete_poll_in_between_neither_counts_nor_resets(self):
        tracker = stale.StaleDeviceTracker(ENTRY)
        devices = [_device("d1", *self.KEY)]
        self._poll(tracker, devices)
        self._poll(tracker, devices, complete=())
        self._poll(tracker, devices)
        assert tracker.missing_count(self.KEY) == 2
        assert self._poll(tracker, devices) == [("d1", self.KEY)]

    def test_shared_device_is_not_removed(self):
        tracker = stale.StaleDeviceTracker(ENTRY)
        devices = [_device("d1", *self.KEY, entries=(ENTRY, "other"))]
        for _ in range(5):
            assert self._poll(tracker, devices) == []

    def test_other_devices_untouched(self):
        tracker = stale.StaleDeviceTracker(ENTRY)
        devices = [
            stale.DeviceRef(id="hub", identifiers=frozenset({(DOMAIN, ENTRY)}), config_entries=frozenset({ENTRY})),
            _device("d2", "GitRepository", "apps", "web"),  # present
        ]
        for _ in range(5):
            assert self._poll(tracker, devices, present=[("GitRepository", "apps", "web")],
                              complete=("Kustomization", "GitRepository")) == []

    def test_counts_dropped_for_devices_deleted_by_hand(self):
        tracker = stale.StaleDeviceTracker(ENTRY)
        self._poll(tracker, [_device("d1", *self.KEY)])
        self._poll(tracker, [])  # the user deleted it
        assert tracker.missing_count(self.KEY) == 0

    def test_same_name_other_kind_is_separate(self):
        tracker = stale.StaleDeviceTracker(ENTRY)
        devices = [_device("d1", *self.KEY), _device("d2", "HelmRelease", "apps", "web")]
        for _ in range(3):
            result = self._poll(tracker, devices, present=[("HelmRelease", "apps", "web")],
                                complete=("Kustomization", "HelmRelease"))
        assert result == [("d1", self.KEY)]


class TestManualRemoval:
    def _data(self):
        return {"Kustomization": [SimpleNamespace(namespace="apps", name="web")]}

    def test_refused_while_listed(self):
        assert stale.check_manual_removal(ENTRY, _ident("Kustomization", "apps", "web"), self._data()) == (
            False, ("Kustomization", "apps", "web"),
        )

    def test_allowed_when_not_listed(self):
        assert stale.check_manual_removal(ENTRY, _ident("Kustomization", "apps", "gone"), self._data()) == (
            True, ("Kustomization", "apps", "gone"),
        )

    def test_allowed_without_data(self):
        assert stale.check_manual_removal(ENTRY, _ident("Kustomization", "apps", "web"), None)[0] is True

    def test_other_devices_allowed(self):
        assert stale.check_manual_removal(ENTRY, frozenset({(DOMAIN, ENTRY)}), self._data()) == (True, None)


class TestDeviceConfigEntries:
    def test_new_ha_single_entry(self):
        device = SimpleNamespace(config_entry_id="e1", is_composite_device=False)
        # no config_entries attribute is touched (it is a deprecated shim there)
        assert stale.device_config_entries(device) == frozenset({"e1"})

    def test_old_ha_set(self):
        device = SimpleNamespace(config_entries={"e1", "e2"})
        assert stale.device_config_entries(device) == frozenset({"e1", "e2"})

    def test_composite_device_uses_all_entries(self):
        device = SimpleNamespace(config_entry_id="e1", is_composite_device=True, config_entries={"e1", "e2"})
        assert stale.device_config_entries(device) == frozenset({"e1", "e2"})
