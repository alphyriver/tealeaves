"""Writes requirements/models.txt, called by tools/lock.sh (#351): the spaCy models the anonymiser finds names with,
each a release wheel at a fixed address with its hash. They aren't on PyPI, so pip-tools can't lock them from a version.

A model works with one minor version of spaCy, but its wheel doesn't say so, so pip would install one that doesn't
fit. The lock is therefore made for the spaCy in requirements/image.txt, from spaCy's own table of which model fits.

    python tools/lock_models.py [--upgrade]   without --upgrade, the lock changes only when it no longer fits
    python tools/lock_models.py --check       exits 1 if a model doesn't fit image.txt's spaCy, or image.txt lacks what
                                              a model needs; asks no server
"""
from __future__ import annotations

import hashlib
import io
import json
import sys
import urllib.request
import zipfile
from email.parser import Parser

import lock_gpu
from lock_gpu import NEEDS, name_of, needs, pins, unmet

MODELS = ("en_core_web_sm", "zh_core_web_sm", "xx_ent_wiki_sm")   # those Anonymiser loads (tealeaves/privacy/anonymiser.py)
COMPATIBILITY = "https://raw.githubusercontent.com/explosion/spacy-models/master/compatibility.json"
WHEEL = "https://github.com/explosion/spacy-models/releases/download/{0}-{1}/{0}-{1}-py3-none-any.whl"
MADE_FOR = "# Made by tools/lock.sh for spaCy "


def minor(version: str) -> str:
    return ".".join(version.split(".")[:2])


def problems() -> list[str]:
    """Why the models don't fit requirements/image.txt; empty when they do."""
    lock, image = lock_gpu.REQ / "models.txt", pins(lock_gpu.REQ / "image.txt")
    models, spacy = pins(lock), image.get("spacy", "none")
    if models.keys() != {name_of(m) for m in MODELS}:
        return [f"requirements/models.txt doesn't hold exactly {', '.join(MODELS)}"]
    out = [f"{name} {version} is for spaCy {minor(version)}, and requirements/image.txt has {spacy}"
           for name, version in models.items() if minor(version) != minor(spacy)]
    return out + [f"the spaCy models need {need}, and requirements/image.txt has {has}" for need, has in unmet(lock, image)]


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as r:
        return r.read()


def write() -> None:
    """Lock the newest release of each model that fits image.txt's spaCy."""
    image = pins(lock_gpu.REQ / "image.txt")
    spacy = minor(image["spacy"])
    fits = json.loads(fetch(COMPATIBILITY))["spacy"].get(spacy, {})
    lines, wanted = [], []
    for model in MODELS:
        if not fits.get(model):
            sys.exit(f"{model} has no release for spaCy {spacy} yet: keep requirements/image.txt on the spaCy before it")
        url = WHEEL.format(model, max(fits[model], key=lambda v: [int(n) for n in v.split(".")]))
        wheel = fetch(url)
        with zipfile.ZipFile(io.BytesIO(wheel)) as z:
            metadata = Parser().parsestr(z.read(next(n for n in z.namelist() if n.endswith(".dist-info/METADATA"))).decode())
        wanted.append({"requires_dist": metadata.get_all("Requires-Dist") or []})
        lines.append(f"{name_of(model)} @ {url} \\\n    --hash=sha256:{hashlib.sha256(wheel).hexdigest()}")
    lines = [MADE_FOR + spacy, *(NEEDS + n for n in needs(wanted)), *lines]
    (lock_gpu.REQ / "models.txt").write_text("\n".join(lines) + "\n")


def main() -> None:
    if "--check" not in sys.argv and ("--upgrade" in sys.argv or problems()):
        write()
    if found := problems():
        sys.exit("\n".join(found))


if __name__ == "__main__":
    main()
