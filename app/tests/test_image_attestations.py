"""Every image the release and pre-release workflows push gets a build provenance attestation signed by GitHub (#99)."""

import re
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


@pytest.mark.parametrize("name", ["release.yml", "prerelease.yml"])
def test_each_pushed_image_is_attested_by_its_digest(name):
    job = yaml.safe_load((WORKFLOWS / name).read_text())["jobs"]["images"]
    steps = job["steps"]
    built = [s["id"] for s in steps if s.get("uses", "").startswith("docker/build-push-action@")]
    assert built == ["base", "gpu", "postgres"]
    attests = [s for s in steps if s.get("uses", "").startswith("actions/attest@")]
    assert [s["with"]["subject-digest"] for s in attests] == [f"${{{{ steps.{b}.outputs.digest }}}}" for b in built]
    assert [s["with"]["subject-name"] for s in attests] == [f"${{{{ steps.names.outputs.{b} }}}}" for b in built]
    for s in attests:
        assert re.fullmatch(r"actions/attest@[0-9a-f]{40}", s["uses"])   # pinned, as every action here is
        assert s["with"]["push-to-registry"] is True and "predicate-type" not in s["with"]   # SLSA build provenance
    # each attestation comes after its own image is pushed
    order = [s.get("id") or s.get("with", {}).get("subject-digest") for s in steps]
    for b in built:
        assert order.index(b) < order.index(f"${{{{ steps.{b}.outputs.digest }}}}")
    perms = job["permissions"]
    assert perms["id-token"] == perms["attestations"] == perms["packages"] == "write"
    assert "artifact-metadata" not in perms   # only for linked-artifact records, which this repository doesn't use


def test_the_notes_say_how_to_check_an_image():
    for name in ("release.yml", "prerelease.yml"):
        assert "gh attestation verify oci://" in (WORKFLOWS / name).read_text()
    docs = (WORKFLOWS.parents[1] / "docs" / "install" / "updating.md").read_text()
    assert "gh attestation verify oci://ghcr.io/kissahq/tealeaves/app:X.Y.Z -R kissahq/tealeaves" in docs
    # images up to 0.12.0 were signed under the owner of that time, and only the registry still has their signatures (#436)
    assert "oci://ghcr.io/alphyriver/tealeaves/app:0.12.0 -R alphyriver/tealeaves --bundle-from-oci" in docs
    assert "Enterprise Cloud" not in docs
