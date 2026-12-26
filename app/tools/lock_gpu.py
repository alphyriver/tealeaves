"""Writes the GPU image's lock files, called by tools/lock.sh (#161): requirements/torch.txt (PyTorch and its CUDA
libraries, from requirements/torch.in) and requirements/gpu.txt (what the gpu extra adds to that and image.txt).

pip-tools would download every wheel of every platform to hash it, many GB here. pip reports the wheel it would
install and the hash its index gives for it, so each lock holds one wheel a package: the one for the machine this runs
on, which must be Linux on x86-64 with Python 3.12, as the image is.

    python tools/lock_gpu.py [--upgrade]   without --upgrade, versions already in gpu.txt are kept where they still fit.
                                           torch.txt changes only when torch.in does: it is a 7 GB image layer
    python tools/lock_gpu.py --check       exits 1 if a lock was made from other requirements, or image.txt no longer
                                           has what the GPU packages need of it; asks no index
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

from pip._vendor.packaging.requirements import Requirement

APP = Path(__file__).resolve().parent.parent
REQ = APP / "requirements"
# Packages that PyTorch caps and image.txt has newer: gpu.txt, installed last, puts PyTorch's version back.
TORCH_CAPS = {"setuptools"}
MADE_FROM = "# Made by tools/lock.sh from: "
NEEDS = "# needs of image.txt: "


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
    image = pins(REQ / "image.txt")
    for line in (REQ / "gpu.txt").read_text().splitlines() if (REQ / "gpu.txt").exists() else ():
        if line.startswith(NEEDS):
            need = Requirement(line.removeprefix(NEEDS))
            has = image.get(name_of(need.name))
            if has is None or not need.specifier.contains(has, prereleases=True):
                out.append(f"the GPU packages need {need}, and requirements/image.txt has {has or 'none'}")
    return out


def needs(packages: list[dict], image: dict[str, str]) -> list[str]:
    """What packages (pip's metadata) ask of those in image.txt. gpu.txt records it, as CI doesn't build the GPU image:
    a newer version in image.txt could otherwise break the next release's."""
    found = set()
    for p in packages:
        for r in map(Requirement, p.get("requires_dist", [])):
            if name_of(r.name) in image and name_of(r.name) not in TORCH_CAPS and (
                    r.marker is None or r.marker.evaluate({"extra": ""})):
                found.add(f"{name_of(r.name)}{r.specifier}")
    return sorted(found)


def resolve(args: list[str], keep: dict[str, str]) -> list[dict]:
    """pip's report of everything it would install for args, with keep's versions."""
    with tempfile.NamedTemporaryFile("w", suffix=".txt") as constraints:
        constraints.write("".join(f"{n}=={v}\n" for n, v in keep.items()))
        constraints.flush()
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--dry-run", "--ignore-installed",
                            "--only-binary=:all:", "--report", "-", "-c", constraints.name, *args],
                           capture_output=True, text=True)
    if "ResolutionImpossible" in r.stderr:
        raise ValueError(f"pip found no versions that fit together:\n{r.stderr}")
    if r.returncode:  # the network or an index, say: not a reason to let the versions go
        sys.exit(f"pip failed:\n{r.stderr}")
    return json.loads(r.stdout)["install"]


def write(lock: str, args: list[str], fixed: dict[str, str], old: dict[str, str], without=frozenset(), image=None) -> None:
    """Resolve args with fixed's versions, and old's where they still fit, and write lock without those packages, with
    what they all need of image's."""
    try:
        found = resolve(args, {**old, **fixed})
    except ValueError:
        if not old:
            raise
        print(f"{lock}: the versions in it no longer fit, so it is resolved anew", file=sys.stderr)
        found = resolve(args, fixed)
    lines = [MADE_FROM + made_from()[lock]]
    lines += [NEEDS + n for n in needs([i["metadata"] for i in found if name_of(i["metadata"]["name"]) not in (image or {})],
                                       image or {})]
    wheels = {name_of(i["metadata"]["name"]): (i["metadata"]["version"], i["download_info"]["archive_info"]["hashes"]["sha256"])
              for i in found}
    lines += [f"{n}=={v} \\\n    --hash=sha256:{h}" for n, (v, h) in sorted(wheels.items()) if n not in without]
    (REQ / lock).write_text("\n".join(lines) + "\n")


def main() -> None:
    if "--check" in sys.argv:
        if found := problems():
            sys.exit("\n".join(found))
        return
    if (sys.version_info[:2], sys.platform, platform.machine()) != ((3, 12), "linux", "x86_64"):
        sys.exit("lock_gpu.py: the GPU locks can only be made with Python 3.12 on Linux x86-64")
    lock = REQ / "torch.txt"
    if not lock.exists() or lock.read_text().split("\n", 1)[0] != MADE_FROM + made_from()["torch.txt"]:
        write("torch.txt", torch_in_args(), {}, {})
    # image.txt is installed after PyTorch, so its version of a package both have is the one that stays.
    torch, image = pins(REQ / "torch.txt"), pins(REQ / "image.txt")
    installed = {**torch, **{n: v for n, v in image.items() if n not in TORCH_CAPS}}
    index = [a for line in torch_in() if line.startswith("--index-url") for a in ("--extra-index-url", line.split()[1])]
    write("gpu.txt", [*index, *gpu_extra()], installed, {} if "--upgrade" in sys.argv else pins(REQ / "gpu.txt"),
          installed.keys() - {n for n in TORCH_CAPS if n in image and image[n] != torch.get(n)}, image)


def torch_in_args() -> list[str]:
    return [a for line in torch_in() for a in line.split()]


if __name__ == "__main__":
    main()
