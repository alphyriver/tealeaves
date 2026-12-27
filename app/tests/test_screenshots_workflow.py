"""The key that writes to the screenshots repository stays away from the packages the pages are taken with (#436)."""
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "screenshots.yml"


def test_only_a_job_that_installs_nothing_gets_the_key():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    assert [name for name, job in jobs.items() if "SCREENSHOTS_DEPLOY_KEY" in str(job)] == ["save"]
    save = jobs["save"]
    assert save["permissions"] == {} and save["needs"] == "screenshots"
    assert [step["uses"].split("@")[0] for step in save["steps"] if "uses" in step] == ["actions/download-artifact"]
    assert not any(word in str(save) for word in ("pip ", "npm ", "setup-python", "actions/checkout"))
