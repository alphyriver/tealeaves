"""Puts main's picture in place of one that differs from it by a shade nobody can see (#442).

    python -m e2e.unchanged --out screenshots     # from the app folder, after the pictures are taken

The same page on another machine now and then gets a few pixels that are one shade lighter or darker, on a rounded corner or
in text. Such a picture isn't a change of the page, so it shouldn't be listed as one. Main's pictures are in a
repository that anyone can read: PICTURES_REPOSITORY, which .github/workflows/screenshots.yml sets. Where that can't be
reached, as in a fork, or has none yet, every picture stays as it was taken.
"""
from __future__ import annotations

import argparse
import io
import os
import subprocess
import tempfile
from functools import reduce
from pathlib import Path

from PIL import Image, ImageChops

SHADES = 2    # of 255, the most a pixel may differ in any colour
PIXELS = 100  # that may differ at all: a wide, faint change is one somebody made


def alike(was: bytes, now: bytes) -> bool:
    a, b = (Image.open(io.BytesIO(x)).convert("RGBA") for x in (was, now))
    if a.size != b.size:
        return False
    by = reduce(ImageChops.lighter, ImageChops.difference(a, b).split()).histogram()  # pixels by the most any colour differs
    return sum(by[SHADES + 1:]) == 0 and sum(by[1:]) <= PIXELS


def _git(*args, given: bytes = b"") -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True, input=given).stdout


def of_main(repo: Path) -> dict[str, str]:
    """The files in main's folder: name -> hash. Empty when there is no such folder yet."""
    lines = _git("-C", str(repo), "ls-tree", "HEAD", "main/").decode().splitlines()  # <mode> blob <hash>\tmain/<name>
    return {name.removeprefix("main/"): about.split(" ")[2] for about, name in (line.split("\t") for line in lines)}


def differing(out: Path, repo: Path) -> dict[str, tuple[str, str]]:
    """The pictures in out that main's folder has another file of: name -> the name and the hash of main's, which is a PNG
    where it was saved before #597."""
    was, files = of_main(repo), sorted(p for p in out.iterdir() if p.suffix in (".png", ".webp"))
    now = _git("hash-object", *map(str, files)).decode().split() if files else []
    found = {}
    for p, blob in zip(files, now):
        there = [n for n in (p.name, f"{p.stem}.webp", f"{p.stem}.png") if n in was]
        if there and was[there[0]] != blob:
            found[p.name] = there[0], was[there[0]]
    return found


def put_back(out: Path, repo: Path, alike, on_main: bool = False) -> list[str]:
    """Replaces the pictures that differ by no more than a shade from main's, as alike(main's file, this run's) says, and
    returns their names. On main itself, a PNG makes way for this run's WebP."""
    pictures, same = differing(out, repo), []
    if pictures:  # all of them in one request, as git itself fetches what a clone left out: one by one takes minutes
        _git("-C", str(repo), "-c", "fetch.negotiationAlgorithm=noop", "fetch", "-q", "origin", "--no-tags", "--no-write-fetch-head",
             "--filter=blob:none", "--stdin", given="\n".join(blob for _, blob in pictures.values()).encode())
    for name, (theirs, blob) in pictures.items():
        if on_main and theirs != name and theirs.endswith(".png"):
            continue
        main = _git("-C", str(repo), "cat-file", "blob", blob)
        if alike(main, (out / name).read_bytes()):
            (out / name).unlink()
            (out / theirs).write_bytes(main)
            same.append(name)
    return same


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="screenshots", help="folder with the pictures")
    out = Path(p.parse_args(argv).out)
    owner, repository = os.environ.get("GITHUB_REPOSITORY_OWNER", "kissahq"), os.environ.get("PICTURES_REPOSITORY")
    if not repository:
        p.error("PICTURES_REPOSITORY isn't set: .github/workflows/screenshots.yml has the name")
    with tempfile.TemporaryDirectory() as tmp:
        try:
            _git("clone", "-q", "--depth", "1", "--filter=blob:none", "--no-checkout", "--branch", "main",
                 f"https://github.com/{owner}/{repository}.git", tmp)
        except subprocess.CalledProcessError as e:
            print("Main's pictures can't be read, so every picture stays as it was taken:", e.stderr.decode().strip())
            return 0
        if not of_main(Path(tmp)):
            print("There is no folder main with pictures yet, so every picture stays as it was taken.")
            return 0
        same = put_back(out, Path(tmp), alike, on_main=os.environ.get("GITHUB_REF") == "refs/heads/main")
    print(f"{len(same)} pictures differ from main's by a shade only, so main's are kept: {', '.join(same) or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
