"""Tests for the diagnostics download (diagnostics.py)."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from fluxcd_k8s import diagnostics
from fluxcd_k8s.const import DOMAIN
from fluxcd_k8s.models import parse_flux_resource

ENTRY = "01JENTRY"
SECRET = "hunter2-ghp_supersecret"


def _git_repo():
    raw = {
        "metadata": {"name": "app", "namespace": "flux-system", "generation": 3},
        "spec": {"url": f"https://deploy:{SECRET}@github.com/org/app.git", "interval": "1m"},
        "status": {
            "observedGeneration": 3,
            "conditions": [{
                "type": "Ready", "status": "False", "reason": "GitOperationFailed",
                "message": (
                    f"failed to fetch https://bucket.example.com/x?X-Amz-Signature={SECRET} "
                    f"with Authorization: Bearer {SECRET} token={SECRET} password: {SECRET}"
                ),
                "lastTransitionTime": "2026-12-20T09:00:00Z",
            }],
        },
    }
    return parse_flux_resource(raw, "GitRepository")


def _setup():
    res = _git_repo()
    client = SimpleNamespace(
        _resolved_versions={("source.toolkit.fluxcd.io", "ocirepositories"): "v1beta2"},
        _missing_until={},
        complete_kinds=frozenset({"GitRepository"}),
    )
    coordinator = SimpleNamespace(
        data={"GitRepository": [res]},
        k8s_client=client,
        last_update_success=True,
        last_exception=RuntimeError(f"GET https://u:{SECRET}@api/x failed"),
        update_interval=timedelta(seconds=60),
    )
    entry = SimpleNamespace(
        entry_id=ENTRY,
        title="FluxCD (all namespaces)",
        data={"access_mode": "kubeconfig", "kubeconfig_path": "/home/tj/.kube/config"},
        options={"scan_interval": 30},
    )
    return entry, coordinator, res


class TestEntryDiagnostics:
    def test_no_secret_anywhere(self):
        entry, coordinator, _ = _setup()
        result = diagnostics.build_entry_diagnostics(entry, coordinator, "0.3.0", "37.3.0")
        text = json.dumps(result)
        assert SECRET not in text
        assert "/home/tj" not in text
        assert result["entry"]["data"]["kubeconfig_path"] == diagnostics.REDACTED

    def test_useful_content_survives(self):
        entry, coordinator, _ = _setup()
        result = diagnostics.build_entry_diagnostics(entry, coordinator, "0.3.0", "37.3.0")
        assert result["versions"] == {"integration": "0.3.0", "kubernetes_asyncio": "37.3.0"}
        assert result["coordinator"]["update_interval_seconds"] == 60
        assert result["client"]["resolved_api_versions"] == {"source.toolkit.fluxcd.io/ocirepositories": "v1beta2"}
        assert result["client"]["complete_kinds_last_poll"] == ["GitRepository"]
        assert result["resource_counts"] == {"GitRepository": {"not_ready": 1}}
        res = result["resources"][0]
        assert (res["kind"], res["namespace"], res["name"]) == ("GitRepository", "flux-system", "app")
        assert res["reason"] == "GitOperationFailed"
        assert "github.com/org/app.git" in res["attributes"]["url"]
        assert res["generation"] == 3 and res["observed_generation"] == 3
        assert res["conditions"][0]["type"] == "Ready"


class TestDeviceDiagnostics:
    def test_resource_device(self):
        entry, coordinator, _ = _setup()
        identifiers = {(DOMAIN, f"{ENTRY}_GitRepository_flux-system_app")}
        result = diagnostics.build_device_diagnostics(entry, coordinator, identifiers)
        assert result["resource"]["name"] == "app"
        assert SECRET not in json.dumps(result)

    def test_device_not_in_latest_poll(self):
        entry, coordinator, _ = _setup()
        identifiers = {(DOMAIN, f"{ENTRY}_GitRepository_flux-system_gone")}
        result = diagnostics.build_device_diagnostics(entry, coordinator, identifiers)
        assert result["resource"] is None and result["in_latest_poll"] is False

    def test_other_device(self):
        entry, coordinator, _ = _setup()
        assert diagnostics.build_device_diagnostics(entry, coordinator, {(DOMAIN, ENTRY)}) == {"resource": None}


class TestScrub:
    @pytest.mark.parametrize(
        ("text", "kept"),
        [
            ("failed to clone 'https://user:pw@github.com/org/repo.git'", "github.com/org/repo.git"),
            ("https://s3.example.com/o?X-Amz-Signature=abc&X-Amz-Credential=def", "https://s3.example.com/o?"),
            ("Authorization: Bearer abcdefgh12345678", "Authorization"),
            ("token=abc password: def \"secret\": \"ghi\" api_key=jkl", "token="),
        ],
    )
    def test_secrets_removed(self, text, kept):
        out = diagnostics.scrub(text)
        assert diagnostics.REDACTED in out
        assert kept in out
        for secret in ("pw@", "abc&", "abcdefgh12345678", "=abc", "def", "ghi", "jkl"):
            if secret in text:
                assert secret not in out.replace(diagnostics.REDACTED, "")

    @pytest.mark.parametrize(
        "text",
        [
            "stored artifact for revision 'main@sha1:0123456789abcdef'",
            "Applied revision: main@sha1:0123abcd",
            "oci://ghcr.io/stefanprodan/manifests/podinfo:6.7.1",
            "Helm upgrade succeeded for release apps/web.v3 with chart web@1.2.3",
        ],
    )
    def test_ordinary_messages_untouched(self, text):
        assert diagnostics.scrub(text) == text
