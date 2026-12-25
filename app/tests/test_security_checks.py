"""The security checks (#159): the exceptions file and its reader, the Trivy summary, and the workflows that run
them on every pull request and before a release."""
import datetime as dt
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
TOOLS = Path(__file__).resolve().parents[1] / "tools"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sx = _load("security_exceptions")
ts = _load("trivy_summary")
TODAY = dt.date(2027, 1, 15)


def _write(tmp_path, data):
    p = tmp_path / "exceptions.yaml"
    p.write_text(yaml.safe_dump(data))
    return p


def test_the_repository_file_is_valid_today():
    ex = sx.load()
    assert set(ex) == set(sx.SECTIONS)
    for section, entries in ex.items():
        for e in entries:
            assert str(e["reason"]).strip() and e["review_by"] >= dt.date.today(), (section, e)


def test_every_entry_needs_its_key_a_reason_and_a_date(tmp_path):
    p = _write(tmp_path, {"pip_audit": [{"id": "GHSA-1", "review_by": "2027-06-01"},
                                        {"reason": "no id", "review_by": "2027-06-01"}],
                          "gitleaks": [{"fingerprint": "c:f:r:1", "reason": "test value", "review_by": "soon"}]})
    with pytest.raises(sx.ExceptionsError) as e:
        sx.load(p, today=TODAY)
    msg = str(e.value)
    assert "pip_audit GHSA-1: no reason" in msg
    assert "pip_audit[2]: no id" in msg
    assert "gitleaks c:f:r:1: review_by must be a date" in msg


def test_an_entry_past_its_review_date_fails(tmp_path):
    p = _write(tmp_path, {"trivy": [{"id": "CVE-2026-1", "reason": "r", "review_by": dt.date(2027, 1, 14)}]})
    with pytest.raises(sx.ExceptionsError, match="CVE-2026-1: review date 2027-01-14 has passed"):
        sx.load(p, today=TODAY)
    assert sx.load(p, today=dt.date(2027, 1, 14))["trivy"][0]["id"] == "CVE-2026-1"   # the day itself still counts


def test_unknown_sections_and_shapes_are_refused(tmp_path):
    with pytest.raises(sx.ExceptionsError, match="unknown section 'npm'"):
        sx.load(_write(tmp_path, {"npm": []}), today=TODAY)
    with pytest.raises(sx.ExceptionsError, match="trivy: expected a list"):
        sx.load(_write(tmp_path, {"trivy": {"id": "x"}}), today=TODAY)
    with pytest.raises(sx.ExceptionsError, match="paths must be a list"):
        sx.load(_write(tmp_path, {"trivy": [{"id": "x", "reason": "r", "review_by": "2027-06-01",
                                             "paths": "usr/bin/x"}]}), today=TODAY)


def test_what_each_scanner_reads(tmp_path):
    p = _write(tmp_path, {
        "pip_audit": [{"id": "GHSA-aaaa", "reason": "r", "review_by": "2027-06-01"}],
        "trivy": [{"id": "CVE-2026-9", "reason": "Not\n reachable.", "review_by": "2027-06-01",
                   "paths": ["usr/bin/x"]}],
        "trivy_skip_files": [{"path": "usr/local/bin/gosu", "reason": "r", "review_by": "2027-06-01"}],
        "gitleaks": [{"fingerprint": "abc:app/t.py:generic-api-key:3", "reason": "r", "review_by": "2027-06-01"}]})
    ex = sx.load(p, today=TODAY)
    assert sx.pip_audit_args(ex) == ["--ignore-vuln", "GHSA-aaaa"]
    assert sx.trivy_skip_files(ex) == ["--skip-files", "usr/local/bin/gosu"]
    assert sx.gitleaks_ignore(ex) == "abc:app/t.py:generic-api-key:3\n"
    assert yaml.safe_load(sx.trivy_ignore(ex)) == {"vulnerabilities": [
        {"id": "CVE-2026-9", "statement": "Not reachable.", "expired_at": "2027-06-01", "paths": ["usr/bin/x"]}]}


def test_an_empty_file_means_no_exceptions(tmp_path):
    p = tmp_path / "exceptions.yaml"
    p.write_text("")
    ex = sx.load(p, today=TODAY)
    assert sx.pip_audit_args(ex) == [] and sx.gitleaks_ignore(ex) == ""
    assert yaml.safe_load(sx.trivy_ignore(ex)) == {"vulnerabilities": []}


def test_the_command_line_refuses_a_bad_file(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sx, "DEFAULT", _write(tmp_path, {"trivy": [{"id": "x"}]}))
    assert sx.main(["check"]) == 1
    assert "trivy x: no reason" in capsys.readouterr().err
    assert sx.main(["pip-audit-args"]) == 1   # every command checks the file first
    assert sx.main(["what"]) == 2


def test_the_command_line_writes_each_file(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sx, "DEFAULT", _write(tmp_path, {
        "gitleaks": [{"fingerprint": "c:f:r:1", "reason": "r", "review_by": "2999-01-01"}],
        "trivy_skip_files": [{"path": "usr/local/bin/gosu", "reason": "r", "review_by": "2999-01-01"}]}))
    assert sx.main(["check"]) == 0
    assert "1 trivy_skip_files, 1 gitleaks" in capsys.readouterr().out
    assert sx.main(["gitleaks-ignore", str(tmp_path / "gl")]) == 0
    assert (tmp_path / "gl").read_text() == "c:f:r:1\n"
    assert sx.main(["trivy-ignore", str(tmp_path / "ti.yaml")]) == 0
    assert yaml.safe_load((tmp_path / "ti.yaml").read_text()) == {"vulnerabilities": []}
    assert sx.main(["trivy-skip-files"]) == 0
    assert capsys.readouterr().out.strip() == "--skip-files usr/local/bin/gosu"
    assert sx.main(["trivy-ignore"]) == 2


def _report(*vulns):
    return {"Results": [{"Target": "img (debian 12)", "Type": "debian", "Vulnerabilities": list(vulns)}]}


def _v(pkg, sev, fixed=""):
    return {"PkgName": pkg, "InstalledVersion": "1", "FixedVersion": fixed, "VulnerabilityID": f"CVE-{pkg}",
            "Severity": sev}


def test_the_image_scan_fails_only_on_what_has_a_fix(tmp_path, capsys):
    path = tmp_path / "r.json"
    path.write_text(json.dumps(_report(_v("libc6", "HIGH"), _v("zlib1g", "CRITICAL", "2"), _v("tar", "MEDIUM", "3"))))
    assert ts.main([str(path), "app-postgres"]) == 1
    out = capsys.readouterr()
    assert "| debian | CRITICAL | fix available | 1 |" in out.out and "| debian | HIGH | no fix yet | 1 |" in out.out
    assert "| zlib1g | 1 | 2 | CVE-zlib1g | CRITICAL |" in out.out and "tar" not in out.out
    assert "1 HIGH or CRITICAL finding(s) have a fixed version" in out.err
    assert ts.main([str(path), "app-gpu", "--report-only"]) == 0

    path.write_text(json.dumps(_report(_v("libc6", "HIGH"))))
    assert ts.main([str(path), "app"]) == 0
    path.write_text(json.dumps({"Results": [{"Target": "img", "Type": "debian"}]}))
    assert ts.main([str(path), "app"]) == 0
    assert "No HIGH or CRITICAL findings." in capsys.readouterr().out


def test_the_checks_run_on_every_pull_request_and_gate_the_release():
    sec = yaml.safe_load((ROOT / ".github/workflows/security.yml").read_text())
    on = sec[True]   # YAML reads the key `on` as true
    assert "pull_request" in on and "workflow_call" in on and on["schedule"]
    assert set(sec["jobs"]) == {"audit", "images", "secrets"}
    text = (ROOT / ".github/workflows/security.yml").read_text()
    assert "--require-hashes -r app/requirements/audit.txt" in text
    assert "-r app/requirements/image.txt -r app/requirements/test.txt" in text
    assert "security_exceptions.py check" in text and "--gitleaks-ignore-path" in text and "--redact" in text
    rel = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    assert rel["jobs"]["security"]["uses"] == "./.github/workflows/security.yml"
    assert "security" in rel["jobs"]["release-please"]["needs"]


def test_the_audit_tools_are_locked_with_hashes():
    lock = (Path(__file__).resolve().parents[1] / "requirements" / "audit.txt").read_text()
    assert "pip-audit==" in lock and "pyyaml==" in lock and "--hash=sha256:" in lock
    assert "requirements/audit.txt" in (TOOLS / "lock.sh").read_text()


def test_the_postgres_image_takes_debian_security_fixes():
    df = (Path(__file__).resolve().parents[1] / "postgres" / "Dockerfile").read_text()
    assert "apt-get upgrade -y" in df


def test_the_gpu_image_installs_one_pinned_pytorch():
    """#161: PyTorch's 7 GB layer depends only on its version, so the version is pinned: a range let a release built
    after a new PyTorch came out ship a new layer the server pulled whole."""
    import re
    df = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    pin = re.search(r"^ARG TORCH_VERSION=(\d+\.\d+\.\d+)$", df, re.M)
    assert pin, "the GPU stage pins PyTorch with ARG TORCH_VERSION=x.y.z"
    assert 'pip install --index-url https://download.pytorch.org/whl/cu128 "torch==${TORCH_VERSION}"' in df
    assert not [line for line in df.splitlines() if line.startswith("RUN") and "torch>=" in line]
