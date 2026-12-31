"""Keeps the pictures as lossless WebP, about a third of a PNG's size with every pixel the same (#597).

    python -m e2e.smaller --out screenshots     # from the app folder, after the pictures are taken

The repository tealeaves-screenshots keeps every picture for good, so its size is what they were when they were saved. The
README's own pictures (readme-*) stay PNG, as they are copied from there into docs/assets.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

LONGEST = 16383  # pixels, the most that a WebP can be high or wide


def smaller(png: Path) -> int:
    """Puts a WebP in the PNG's place, once it is sure to show the same, and returns the bytes saved. The same picture gives
    the same file each time, with one version of Pillow: pyproject.toml pins it."""
    webp, was = png.with_suffix(".webp"), png.stat().st_size
    with Image.open(png) as picture:
        if max(picture.size) > LONGEST:
            print(f"{png.name} is {picture.height:,} pixels high, more than a WebP can be, so it stays a PNG")
            return 0
        picture.load()
        picture.save(webp, lossless=True, exact=True, quality=75, method=4)  # exact: also the colour of what can't be seen
        with Image.open(webp) as now:
            if now.size != picture.size or now.convert("RGBA").tobytes() != picture.convert("RGBA").tobytes():
                raise ValueError(f"{webp.name} isn't the same picture as {png.name}")
    png.unlink()
    return was - webp.stat().st_size


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="screenshots", help="folder with the PNGs")
    pictures = sorted(f for f in Path(p.parse_args(argv).out).glob("*.png") if not f.name.startswith("readme-"))
    with ThreadPoolExecutor() as at_once:
        saved = sum(at_once.map(smaller, pictures))
    print(f"WebP now: {sum(not f.exists() for f in pictures)} of {len(pictures)} pictures, {saved / 1e6:.1f} MB smaller together")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
