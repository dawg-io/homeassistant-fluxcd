"""HACS installs from a release zip, so releases carry an asset whose downloads are counted.

Before this, releases had no assets, so the README's Downloads badge (and HACS's Downloads
column) always read 0.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HACS = json.loads((REPO / "hacs.json").read_text(encoding="utf-8"))
WORKFLOW = REPO / ".github" / "workflows" / "release-zip.yml"


def test_hacs_installs_from_the_release_zip():
    assert HACS.get("zip_release") is True
    assert HACS.get("filename") == "fluxcd_k8s.zip"


def test_default_branch_is_not_offered():
    """With zip_release HACS fetches the zip for any ref picked, and a branch has none."""
    assert HACS.get("hide_default_branch") is True


def test_published_releases_get_the_zip():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert re.search(r"release:\s*\n\s*types: \[published\]", workflow)
    assert "gh release upload" in workflow
    assert f'$GITHUB_WORKSPACE/{HACS["filename"]}' in workflow
    # The files go at the top of the zip: HACS unpacks it into custom_components/fluxcd_k8s.
    assert "cd custom_components/fluxcd_k8s\n" in workflow


def test_readme_downloads_badge():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    badges = re.findall(r"https://img\.shields\.io/github/downloads/[^)\s?]+", readme)
    assert badges == ["https://img.shields.io/github/downloads/dawg-io/homeassistant-fluxcd/total"]
