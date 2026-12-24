"""Turns a Trivy image report (JSON) into the job summary, and fails on what can be fixed (#159).

    python app/tools/trivy_summary.py REPORT.json NAME [--report-only] >> "$GITHUB_STEP_SUMMARY"

Counts every HIGH and CRITICAL finding by where it is and whether a fixed version exists, and lists the ones with a
fix. Exits 1 if any HIGH or CRITICAL finding has a fixed version (a rebuild or a bump would remove it), unless
--report-only. Findings with no fix yet are counted, not failed on: nothing in this repo can remove them. Exceptions
are applied by Trivy itself (--ignorefile, --skip-files), from .github/security-exceptions.yaml.
"""
from __future__ import annotations

import json
import sys
from collections import Counter

FAIL_ON = ("CRITICAL", "HIGH")


def findings(report: dict) -> list[dict]:
    rows = []
    for result in report.get("Results") or []:
        for v in result.get("Vulnerabilities") or []:
            if v.get("Severity") in FAIL_ON:
                rows.append({"where": result.get("Type") or result.get("Target") or "?",
                             "package": v.get("PkgName", "?"), "installed": v.get("InstalledVersion", ""),
                             "fixed": v.get("FixedVersion") or "", "id": v.get("VulnerabilityID", "?"),
                             "severity": v["Severity"]})
    return rows


def markdown(name: str, rows: list[dict]) -> str:
    fixable = [r for r in rows if r["fixed"]]
    counts = Counter((r["where"], r["severity"], "fix available" if r["fixed"] else "no fix yet") for r in rows)
    out = [f"### Image scan: {name}", ""]
    if not rows:
        return "\n".join(out + ["No HIGH or CRITICAL findings.", ""])
    out += ["| where | severity | status | findings |", "|---|---|---|---|"]
    out += [f"| {w} | {s} | {f} | {n} |" for (w, s, f), n in sorted(counts.items())]
    if fixable:
        out += ["", "With a fixed version:", "", "| package | installed | fixed in | id | severity |",
                "|---|---|---|---|---|"]
        out += [f"| {r['package']} | {r['installed']} | {r['fixed']} | {r['id']} | {r['severity']} |"
                for r in sorted(fixable, key=lambda r: (r["package"], r["id"]))]
    return "\n".join(out + [""])


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    with open(argv[0]) as f:
        rows = findings(json.load(f))
    print(markdown(argv[1], rows))
    fixable = sum(1 for r in rows if r["fixed"])
    if fixable and "--report-only" not in argv:
        print(f"{argv[1]}: {fixable} HIGH or CRITICAL finding(s) have a fixed version: rebuild or bump, or add an "
              "exception with a reason to .github/security-exceptions.yaml", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
