"""The security checks' exceptions (#159): one file, .github/security-exceptions.yaml, each entry with a reason and
a date to look again. This checks the file and turns it into what each scanner reads.

    python app/tools/security_exceptions.py check               # every entry has a reason and a date not yet past
    python app/tools/security_exceptions.py pip-audit-args      # --ignore-vuln ID ... for pip-audit
    python app/tools/security_exceptions.py trivy-ignore OUT    # a .trivyignore.yaml for trivy --ignorefile
    python app/tools/security_exceptions.py trivy-skip-files    # --skip-files PATH ... for trivy
    python app/tools/security_exceptions.py gitleaks-ignore OUT # a .gitleaksignore of fingerprints

Every command checks the file first and exits 1 if it is wrong, so a scanner never runs with an expired exception.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import yaml

DEFAULT = Path(__file__).resolve().parents[2] / ".github" / "security-exceptions.yaml"
SECTIONS = {"pip_audit": "id", "trivy": "id", "trivy_skip_files": "path", "gitleaks": "fingerprint"}


class ExceptionsError(ValueError):
    pass


def load(path: Path | None = None, today: dt.date | None = None) -> dict[str, list[dict]]:
    """The file's entries by section (.github/security-exceptions.yaml unless given), checked: a known section, the
    key it names, a reason, a review date that hasn't passed. Raises ExceptionsError listing every problem."""
    path = path or DEFAULT
    today = today or dt.date.today()
    data = yaml.safe_load(path.read_text()) or {}
    if not isinstance(data, dict):
        raise ExceptionsError(f"{path.name}: expected sections, got {type(data).__name__}")
    problems, out = [], {}
    for section in data:
        if section not in SECTIONS:
            problems.append(f"unknown section {section!r} (known: {', '.join(SECTIONS)})")
    for section, key in SECTIONS.items():
        entries = data.get(section) or []
        if not isinstance(entries, list):
            problems.append(f"{section}: expected a list")
            continue
        out[section] = []
        for i, e in enumerate(entries, 1):
            where = f"{section}[{i}]"
            if not isinstance(e, dict):
                problems.append(f"{where}: expected a mapping")
                continue
            if not str(e.get(key) or "").strip():
                problems.append(f"{where}: no {key}")
            where = f"{section} {e.get(key) or i}"
            if not str(e.get("reason") or "").strip():
                problems.append(f"{where}: no reason")
            review = e.get("review_by")
            if isinstance(review, str):
                try:
                    review = dt.date.fromisoformat(review)
                except ValueError:
                    review = None
            if not isinstance(review, dt.date):
                problems.append(f"{where}: review_by must be a date (YYYY-MM-DD)")
            elif review < today:
                problems.append(f"{where}: review date {review} has passed: look again, then remove it or move the date")
            paths = e.get("paths")
            if paths is not None and not (isinstance(paths, list) and all(isinstance(p, str) for p in paths)):
                problems.append(f"{where}: paths must be a list of file paths")
            out[section].append(e)
    if problems:
        raise ExceptionsError("\n".join(problems))
    return out


def pip_audit_args(ex: dict) -> list[str]:
    return [arg for e in ex["pip_audit"] for arg in ("--ignore-vuln", str(e["id"]))]


def trivy_ignore(ex: dict) -> str:
    """Trivy's YAML ignore file: each vulnerability with its reason as the statement, and the review date as the day
    Trivy stops ignoring it, so an entry can't outlive its date even if `check` didn't run."""
    rows = []
    for e in ex["trivy"]:
        row = {"id": str(e["id"]), "statement": " ".join(str(e["reason"]).split()),
               "expired_at": str(e["review_by"])}
        if e.get("paths"):
            row["paths"] = list(e["paths"])
        rows.append(row)
    return yaml.safe_dump({"vulnerabilities": rows}, sort_keys=False)


def trivy_skip_files(ex: dict) -> list[str]:
    return [arg for e in ex["trivy_skip_files"] for arg in ("--skip-files", str(e["path"]))]


def gitleaks_ignore(ex: dict) -> str:
    return "".join(f"{e['fingerprint']}\n" for e in ex["gitleaks"])


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("check", "pip-audit-args", "trivy-ignore", "trivy-skip-files", "gitleaks-ignore"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        ex = load()
    except (ExceptionsError, OSError, yaml.YAMLError) as e:
        print(f"security-exceptions.yaml:\n{e}", file=sys.stderr)
        return 1
    cmd = argv[0]
    if cmd == "check":
        print(", ".join(f"{len(v)} {k}" for k, v in ex.items()) + ": every entry has a reason and a review date ahead")
    elif cmd == "pip-audit-args":
        print(" ".join(pip_audit_args(ex)))
    elif cmd == "trivy-skip-files":
        print(" ".join(trivy_skip_files(ex)))
    elif len(argv) != 2:
        print(f"usage: {cmd} OUT", file=sys.stderr)
        return 2
    else:
        Path(argv[1]).write_text(trivy_ignore(ex) if cmd == "trivy-ignore" else gitleaks_ignore(ex))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
