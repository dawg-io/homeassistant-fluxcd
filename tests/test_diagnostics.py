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


DIGEST = 'Digest username="deploy", realm="git", nonce="n0nce", response="6629fae49393a05397450978507c4ef1"'


def _leaky_setup():
    """A resource message with a Digest credential and the kubeconfig path in it."""
    entry, coordinator, res = _setup()
    res.message = (
        f"auth failed: Authorization: {DIGEST}\n"
        f"retry with {DIGEST}\n"
        "could not read /home/tj/.kube/config: permission denied"
    )
    coordinator.last_exception = OSError(
        "Cannot connect to host 10.20.30.40:6443 using /home/tj/.kube/config"
    )
    return entry, coordinator, res


class TestFreeTextLeaks:
    """Both endpoints: whole Digest values and the kubeconfig path are removed."""

    def _check(self, result):
        text = json.dumps(result)
        for leak in ("6629fae4", "n0nce", 'username=\\"deploy', "/home/tj", "10.20.30.40"):
            assert leak not in text, leak
        return text

    def test_entry(self):
        entry, coordinator, _ = _leaky_setup()
        result = diagnostics.build_entry_diagnostics(entry, coordinator, "0.3.0", "37.3.0")
        self._check(result)
        assert result["coordinator"]["last_error"] == {"type": "OSError"}
        assert "permission denied" in result["resources"][0]["message"]

    def test_device(self):
        entry, coordinator, _ = _leaky_setup()
        identifiers = {(DOMAIN, f"{ENTRY}_GitRepository_flux-system_app")}
        result = diagnostics.build_device_diagnostics(entry, coordinator, identifiers)
        self._check(result)

    def test_expanded_path_from_options(self, monkeypatch):
        monkeypatch.setenv("KCFG_DIR", "/srv/private-kube")
        entry, coordinator, res = _setup()
        entry.options = {"kubeconfig_path": "$KCFG_DIR/config"}
        res.message = "open /srv/private-kube/config: no such file"
        result = diagnostics.build_entry_diagnostics(entry, coordinator, None, None)
        assert "/srv/private-kube" not in json.dumps(result)


class TestQuotedAndShortCredentials:
    """JSON-style quoted header keys and short credentials, on both endpoints."""

    MESSAGE = (
        'request headers {"Authorization": "Basic dTpw", "X": "y"}\n'
        "retried with Bearer ab1 and failed\n"
        "'proxy-authorization': 'Digest username=\"u\"'"
    )

    def _check(self, result):
        text = json.dumps(result)
        for leak in ("dTpw", "ab1", 'username=\\"u'):
            assert leak not in text, leak

    def test_entry(self):
        entry, coordinator, res = _setup()
        res.message = self.MESSAGE
        self._check(diagnostics.build_entry_diagnostics(entry, coordinator, None, None))

    def test_device(self):
        entry, coordinator, res = _setup()
        res.message = self.MESSAGE
        identifiers = {(DOMAIN, f"{ENTRY}_GitRepository_flux-system_app")}
        self._check(diagnostics.build_device_diagnostics(entry, coordinator, identifiers))


class TestErrorSummary:
    def test_none(self):
        assert diagnostics._error_summary(None) is None

    def test_http_status_from_cause(self):
        cause = Exception("Unauthorized: token abc")
        cause.status = 401
        try:
            try:
                raise cause
            except Exception as err:
                raise RuntimeError("Error fetching data: https://10.0.0.1:6443") from err
        except RuntimeError as exc:
            summary = diagnostics._error_summary(exc)
        assert summary == {"type": "RuntimeError", "cause": "Exception", "http_status": 401}


class TestScrub:
    @pytest.mark.parametrize(
        ("text", "kept"),
        [
            ("failed to clone 'https://user:pw@github.com/org/repo.git'", "github.com/org/repo.git"),
            ("https://s3.example.com/o?X-Amz-Signature=abc&X-Amz-Credential=def", "https://s3.example.com/o?"),
            ("Authorization: Bearer abcdefgh12345678", "Authorization"),
            ('Authorization: Digest username="u", response="abcdefgh12345678"', "Authorization"),
            ("WWW: Negotiate YIIabcdefgh12345678", "Negotiate"),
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
