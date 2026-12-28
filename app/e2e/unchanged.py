"""Puts main's picture in place of one that differs from it by a shade nobody can see (#442).

    python -m e2e.unchanged --out screenshots     # from the app folder, after the pictures are taken

The same page on another machine now and then gets a few pixels that are one shade lighter or darker, on a rounded corner or
in text. Such a picture isn't a change of the page, so it shouldn't be listed as one. Main's pictures are in the repository
tealeaves-screenshots, which anyone can read. Where that can't be reached, as in a fork, every picture stays as it was taken.
"""
from __future__ import annotations

import argparse
import base64
import os
import subprocess
import tempfile
from pathlib import Path

SHADES = 2    # of 255, the most a pixel may differ in any colour
PIXELS = 100  # that may differ at all: a wide, faint change is one somebody made

COMPARE = """async ([pair, shades, most]) => {
    const [a, b] = await Promise.all(pair.map(async (png) => {
        const picture = new Image(); picture.src = 'data:image/png;base64,' + png; await picture.decode();
        const canvas = document.createElement('canvas'); canvas.width = picture.width; canvas.height = picture.height;
        const on = canvas.getContext('2d'); on.drawImage(picture, 0, 0);
        return on.getImageData(0, 0, canvas.width, canvas.height); }));
    if (a.width !== b.width || a.height !== b.height) return false;
    let pixels = 0, last = -1;  // the pixel counted last, as each has four numbers
    for (let i = 0; i < a.data.length; i++) {
        const by = Math.abs(a.data[i] - b.data[i]);
        if (by > shades) return false;
        if (by && last !== i >> 2) { last = i >> 2; if (++pixels > most) return false; }
    }
    return true; }"""


def _git(*args, given: bytes = b"") -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True, input=given).stdout


def of_main(repo: Path) -> dict[str, str]:
    """The files in main's folder: name -> hash. Empty when there is no such folder yet."""
    lines = _git("-C", str(repo), "ls-tree", "HEAD", "main/").decode().splitlines()  # <mode> blob <hash>\tmain/<name>
    return {name.removeprefix("main/"): about.split(" ")[2] for about, name in (line.split("\t") for line in lines)}


def differing(out: Path, repo: Path) -> dict[str, str]:
    """The pictures in out that main's folder has another file of: name -> the hash of main's."""
    was = of_main(repo)
    files = sorted(p for p in out.glob("*.png") if p.name in was)
    now = _git("hash-object", *map(str, files)).decode().split() if files else []
    return {p.name: was[p.name] for p, blob in zip(files, now) if was[p.name] != blob}


def put_back(out: Path, repo: Path, alike) -> list[str]:
    """Replaces the pictures that differ by no more than a shade from main's, as alike(main's PNG, this run's) says, and
    returns their names."""
    pictures, same = differing(out, repo), []
    if pictures:  # all of them in one request, as git itself fetches what a clone left out: one by one takes minutes
        _git("-C", str(repo), "-c", "fetch.negotiationAlgorithm=noop", "fetch", "-q", "origin", "--no-tags", "--no-write-fetch-head",
             "--filter=blob:none", "--stdin", given="\n".join(pictures.values()).encode())
    for name, blob in pictures.items():
        main = _git("-C", str(repo), "cat-file", "blob", blob)
        if alike(main, (out / name).read_bytes()):
            (out / name).write_bytes(main)
            same.append(name)
    return same


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="screenshots", help="folder with the PNGs")
    out = Path(p.parse_args(argv).out)
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "kissahq")
    with tempfile.TemporaryDirectory() as tmp:
        try:
            _git("clone", "-q", "--depth", "1", "--filter=blob:none", "--no-checkout",
                 f"https://github.com/{owner}/tealeaves-screenshots.git", tmp)
        except subprocess.CalledProcessError as e:
            print("Main's pictures can't be read, so every picture stays as it was taken:", e.stderr.decode().strip())
            return 0
        if not of_main(Path(tmp)):
            print("There is no folder main with pictures yet, so every picture stays as it was taken.")
            return 0
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            same = put_back(out, Path(tmp), lambda *pair: page.evaluate(
                COMPARE, [[base64.b64encode(x).decode() for x in pair], SHADES, PIXELS]))
            browser.close()
    print(f"{len(same)} pictures differ from main's by a shade only, so main's are kept: {', '.join(same) or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
