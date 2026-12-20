"""The hand-run pre-release workflow (.github/workflows/prerelease.yml) leaves the published releases alone."""

from pathlib import Path

import yaml

WF = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "prerelease.yml"


def _wf():
    return yaml.safe_load(WF.read_text())


def test_it_only_runs_by_hand():
    on = _wf()[True]  # YAML reads the bare key `on` as True
    assert list(on) == ["workflow_dispatch"]
    assert on["workflow_dispatch"]["inputs"]["tag"]["required"] is True


def test_it_never_moves_the_latest_image():
    steps = _wf()["jobs"]["images"]["steps"]
    tags = [s["with"]["tags"] for s in steps if "tags" in s.get("with", {})]
    assert len(tags) == 3
    assert all(t.startswith("${{ steps.names.outputs.") for t in tags)
    names = next(s for s in steps if s.get("name") == "Image names and tags")["run"]
    assert "latest" not in names and ":$TAG,$ref:sha-$SHA" in names


def test_its_release_is_a_pre_release_that_never_replaces_one():
    steps = {s.get("name"): s for s in _wf()["jobs"]["images"]["steps"]}
    run = steps["Create the GitHub pre-release"]["run"]
    assert "gh release create" in run and "--prerelease" in run and "--latest=false" in run
    for verb in ("gh release edit", "gh release delete", "--clobber", "-X PATCH", "-X DELETE", "git push", "git tag"):
        assert verb not in WF.read_text()


def test_the_tag_must_be_a_release_candidate_of_the_built_version():
    steps = {s.get("name"): s for s in _wf()["jobs"]["images"]["steps"]}
    assert "-rc\\.[0-9]+$" in steps["Check the tag"]["run"]
    assert '"${TAG%-rc.*}"' in steps["Check the version matches the tag"]["run"]


def test_inputs_reach_the_shell_only_through_the_environment():
    for step in _wf()["jobs"]["images"]["steps"]:
        assert "inputs." not in step.get("run", "")
