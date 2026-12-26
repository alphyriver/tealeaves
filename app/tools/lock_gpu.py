"""Writes the GPU image's lock files, called by tools/lock.sh (#161): requirements/torch.txt (PyTorch and its CUDA
libraries, from requirements/torch.in) and requirements/gpu.txt (what the gpu extra adds to that and image.txt).

pip-tools would download every wheel of every platform to hash it, many GB here. pip reports the wheel it would
install and the hash its index gives for it, so each lock holds one wheel a package: the one for the machine this runs
on, which must be Linux on x86-64 with Python 3.12, as the image is.

    python tools/lock_gpu.py [--upgrade]   without --upgrade, versions already in a lock are kept where they still fit
    python tools/lock_gpu.py --check       exits 1 if a lock was made from other requirements; asks no index
"""
from __future__ import annotations

import json
import platform
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
REQ = APP / "requirements"
# Packages that PyTorch caps and image.txt has newer: gpu.txt, installed last, puts PyTorch's version back.
TORCH_CAPS = {"setuptools"}
MADE_FROM = "# Made by tools/lock.sh from: "


def name_of(package: str) -> str:
    return re.sub(r"[-_.]+", "-", package).lower()


def pins(path: Path) -> dict[str, str]:
    """name -> version of each package in a lock file."""
    if not path.exists():
        return {}
    return {name_of(n): v for n, v in re.findall(r"^([A-Za-z0-9._-]+)==([^\s;\\]+)", path.read_text(), re.M)}


def torch_in() -> list[str]:
    return [line for line in (REQ / "torch.in").read_text().splitlines() if line and not line.startswith("#")]


def gpu_extra() -> list[str]:
    return tomllib.loads((APP / "pyproject.toml").read_text())["project"]["optional-dependencies"]["gpu"]


def made_from() -> dict[str, str]:
    """What each lock is resolved from, as its first line records it."""
    return {"torch.txt": " ".join(torch_in()), "gpu.txt": " ".join([*gpu_extra(), "on", *torch_in()])}


def problems() -> list[str]:
    """Why the locks don't fit the requirements they should be made from; empty when they do."""
    out = []
    for lock, source in made_from().items():
        path = REQ / lock
        first = path.read_text().split("\n", 1)[0] if path.exists() else ""
        if first != MADE_FROM + source:
            out.append(f"requirements/{lock} was made from other requirements")
    both = pins(REQ / "gpu.txt").keys() & (pins(REQ / "image.txt").keys() | pins(REQ / "torch.txt").keys()) - TORCH_CAPS
    if both:
        out.append(f"requirements/gpu.txt repeats packages of the other locks: {', '.join(sorted(both))}")
    return out


def resolve(args: list[str], keep: dict[str, str]) -> dict[str, tuple[str, str]]:
    """name -> (version, sha256) of everything pip would install for args, with keep's versions."""
    with tempfile.NamedTemporaryFile("w", suffix=".txt") as constraints:
        constraints.write("".join(f"{n}=={v}\n" for n, v in keep.items()))
        constraints.flush()
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--dry-run", "--ignore-installed",
                            "--only-binary=:all:", "--report", "-", "-c", constraints.name, *args],
                           stdout=subprocess.PIPE, text=True)
    if r.returncode:
        raise ValueError("pip found no versions that fit together")
    return {name_of(i["metadata"]["name"]): (i["metadata"]["version"], i["download_info"]["archive_info"]["hashes"]["sha256"])
            for i in json.loads(r.stdout)["install"]}


def write(lock: str, args: list[str], fixed: dict[str, str], old: dict[str, str], without=frozenset()) -> None:
    """Resolve args with fixed's versions, and old's where they still fit, and write lock without those packages."""
    try:
        found = resolve(args, {**old, **fixed})
    except ValueError:
        if not old:
            raise
        print(f"{lock}: the versions in it no longer fit, so it is resolved anew", file=sys.stderr)
        found = resolve(args, fixed)
    lines = [MADE_FROM + made_from()[lock]]
    lines += [f"{n}=={v} \\\n    --hash=sha256:{h}" for n, (v, h) in sorted(found.items()) if n not in without]
    (REQ / lock).write_text("\n".join(lines) + "\n")


def main() -> None:
    if "--check" in sys.argv:
        if found := problems():
            sys.exit("\n".join(found))
        return
    if (sys.version_info[:2], sys.platform, platform.machine()) != ((3, 12), "linux", "x86_64"):
        sys.exit("lock_gpu.py: the GPU locks can only be made with Python 3.12 on Linux x86-64")
    upgrade = "--upgrade" in sys.argv
    write("torch.txt", torch_in_args(), {}, {} if upgrade else pins(REQ / "torch.txt"))
    # image.txt is installed after PyTorch, so its version of a package both have is the one that stays.
    torch, image = pins(REQ / "torch.txt"), pins(REQ / "image.txt")
    installed = {**torch, **{n: v for n, v in image.items() if n not in TORCH_CAPS}}
    index = [a for line in torch_in() if line.startswith("--index-url") for a in ("--extra-index-url", line.split()[1])]
    write("gpu.txt", [*index, *gpu_extra()], installed, {} if upgrade else pins(REQ / "gpu.txt"),
          installed.keys() - {n for n in TORCH_CAPS if n in image and image[n] != torch.get(n)})


def torch_in_args() -> list[str]:
    return [a for line in torch_in() for a in line.split()]


if __name__ == "__main__":
    main()
