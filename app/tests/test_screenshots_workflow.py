"""The browser checks run in parts, side by side, and one required check speaks for all of them (#461). The key that writes
to the screenshots repository stays away from the packages the pages are taken with (#436)."""
import re
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "screenshots.yml"


def test_only_a_job_that_installs_nothing_gets_the_key():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    assert [name for name, job in jobs.items() if "SCREENSHOTS_DEPLOY_KEY" in str(job)] == ["save"]
    save = jobs["save"]
    assert save["permissions"] == {} and save["needs"] == "parts"
    assert [step["uses"].split("@")[0] for step in save["steps"] if "uses" in step] == ["actions/download-artifact"]
    assert not any(word in str(save) for word in ("pip ", "npm ", "setup-python", "actions/checkout"))


def test_nothing_is_saved_without_the_pictures_of_the_pages():
    """The other parts can deliver when that one stopped early, and the folder they'd replace holds the last good ones."""
    save = yaml.safe_load(WORKFLOW.read_text())["jobs"]["save"]["steps"][-1]["run"].splitlines()
    assert [line for line in save if not line.startswith("#")][0] == "[ -f screenshots/index.md ] || exit 0"


def test_the_required_check_passes_only_when_every_part_did():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    whole = jobs["screenshots"]
    assert whole["name"] == "Page screenshots" and whole["needs"] == "parts" and whole["if"] == "always()"
    [step] = whole["steps"]
    assert step["env"]["RESULT"] == "${{ needs.parts.result }}" and step["run"].rstrip().endswith('[ "$RESULT" = success ]')


def test_every_browser_check_runs_in_a_part_that_exists():
    part = yaml.safe_load(WORKFLOW.read_text())["jobs"]["parts"]
    assert part["strategy"]["fail-fast"] is False
    names, run = set(part["strategy"]["matrix"]["part"]), {}
    for step in part["steps"]:
        for check in re.findall(r"python -m e2e\.(\w+)", str(step.get("run"))):
            run[check] = re.findall(r"matrix\.part == '(\w+)'", step["if"])
    checks = {p.stem for p in (WORKFLOW.parents[2] / "app" / "e2e").glob("*.py") if "__main__" in p.read_text()} - {"seed"}
    assert set(run) == checks and all(len(p) == 1 and p[0] in names for p in run.values())
    assert {p[0] for p in run.values()} == names
