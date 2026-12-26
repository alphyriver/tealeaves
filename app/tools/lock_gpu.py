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

import pip
from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.version import Version

APP = Path(__file__).resolve().parent.parent
REQ = APP / "requirements"
# Packages that torch.txt takes from PyPI by address, the newest that PyTorch allows, as PyTorch's own index stops at an
# old version with a known vulnerability (#351). Where that is older than the one in image.txt, gpu.txt, installed last,
# puts it back.
# It takes from PyPI, too, what that index lists without a hash (unhashed, below).
TORCH_CAPS = {"setuptools"}
MADE_FROM = "# Made by tools/lock.sh from: "
NEEDS = "# needs of image.txt: "
# An older pip fills in a hash that the index doesn't give, from the wheel it downloads, so unhashed() would miss it.
OLDEST_PIP = (26, 3, 1)


def name_of(package: str) -> str:
    return re.sub(r"[-_.]+", "-", package).lower()


def pins(path: Path) -> dict[str, str]:
    """name -> version of each package in a lock file, pinned as name==version or as name @ a wheel's address."""
    if not path.exists():
        return {}
    found = re.findall(r"^([A-Za-z0-9._-]+)(?:==([^\s;\\]+)| @ \S+/[^/\s-]+-([^/\s-]+)-\S+\.whl)", path.read_text(), re.M)
    return {name_of(n): version or in_address for n, version, in_address in found}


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
    return out + [f"the GPU packages need {need}, and requirements/image.txt has {has}"
                  for need, has in unmet(REQ / "gpu.txt", pins(REQ / "image.txt"))]


def unmet(lock: Path, image: dict[str, str]) -> list[tuple[Requirement, str]]:
    """What lock records that it needs of image.txt (needs, below) and doesn't get, with what image.txt has."""
    out = []
    for line in lock.read_text().splitlines() if lock.exists() else ():
        if line.startswith(NEEDS):
            need = Requirement(line.removeprefix(NEEDS))
            has = image.get(name_of(need.name))
            if has is None or not need.specifier.contains(has, prereleases=True):
                out.append((need, has or "none"))
    return out


def requirements(packages: list[dict]) -> list[Requirement]:
    """What packages (pip's metadata) ask of others here, without their extras and other systems."""
    asked = [Requirement(r) for p in packages for r in p.get("requires_dist", [])]
    return [r for r in asked if r.marker is None or r.marker.evaluate({"extra": ""})]


def needs(packages: list[dict], image: dict[str, str] | None = None) -> list[str]:
    """What packages ask of those in image.txt, or everything they ask without image. gpu.txt records it, as CI doesn't
    build the GPU image: a newer version in image.txt could otherwise break the next release's."""
    return sorted({f"{name_of(r.name)}{r.specifier}" for r in requirements(packages)
                   if image is None or name_of(r.name) in image and name_of(r.name) not in TORCH_CAPS})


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


def capped(packages: list[dict]) -> list[dict]:
    """pip's report of the TORCH_CAPS packages at the newest versions on PyPI that PyTorch and its packages allow."""
    asked = [f"{name_of(r.name)}{r.specifier}" for r in requirements(packages) if name_of(r.name) in TORCH_CAPS]
    return resolve(asked, {}) if asked else []


def unhashed(found: list[dict]) -> list[dict]:
    """pip's report, from PyPI, of the packages PyTorch's index lists without a hash, at the same versions (#363)."""
    missing = {name_of(i["metadata"]["name"]): i["metadata"]["version"] for i in found
               if not i["download_info"]["archive_info"].get("hashes")}
    asked = [f"{n}=={v}" for n, v in sorted(missing.items()) if n not in TORCH_CAPS]
    return [i for i in resolve(asked, {}) if name_of(i["metadata"]["name"]) in missing] if asked else []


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
    pinned = {name_of(i["metadata"]["name"]): (f"=={i['metadata']['version']}", i) for i in found}
    if lock == "torch.txt":  # installed from PyTorch's index alone, so what comes from PyPI goes in by its address
        pinned |= {name_of(i["metadata"]["name"]): (f" @ {i['download_info']['url']}", i)
                   for i in unhashed(found) + capped([i["metadata"] for i in found])}
    lines += [f"{n}{at} \\\n    --hash=sha256:{i['download_info']['archive_info']['hashes']['sha256']}"
              for n, (at, i) in sorted(pinned.items()) if n not in without]
    (REQ / lock).write_text("\n".join(lines) + "\n")


def main() -> None:
    if "--check" in sys.argv:
        if found := problems():
            sys.exit("\n".join(found))
        return
    if (sys.version_info[:2], sys.platform, platform.machine()) != ((3, 12), "linux", "x86_64"):
        sys.exit("lock_gpu.py: the GPU locks can only be made with Python 3.12 on Linux x86-64")
    if Version(pip.__version__).release < OLDEST_PIP:
        sys.exit(f"lock_gpu.py: the GPU locks need pip {'.'.join(map(str, OLDEST_PIP))} or later, and this is {pip.__version__}")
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
