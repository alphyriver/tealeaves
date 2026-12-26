"""The GPU image's lock files (#161): they fit the requirements they are made from, and the image installs only what
they pin. CI doesn't build that image, so nothing else would notice before a release."""
import re
import shutil
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP / "tools"))
import lock_gpu  # noqa: E402


@pytest.fixture
def copy(tmp_path, monkeypatch):
    """A copy of the lock files and pyproject.toml to change."""
    shutil.copytree(APP / "requirements", tmp_path / "requirements")
    shutil.copy(APP / "pyproject.toml", tmp_path)
    monkeypatch.setattr(lock_gpu, "APP", tmp_path)
    monkeypatch.setattr(lock_gpu, "REQ", tmp_path / "requirements")
    return tmp_path


def _change(path, a, b):
    text = path.read_text()
    assert a in text
    path.write_text(text.replace(a, b, 1))


def test_the_locks_fit_their_requirements():
    assert lock_gpu.problems() == []


def test_pytorch_is_one_version_from_the_cuda_index():
    """The server pulls its 7 GB layer whole each time the version changes, so it never moves by itself."""
    index, torch = lock_gpu.torch_in()
    assert index.startswith("--index-url https://download.pytorch.org/whl/cu") and re.fullmatch(r"torch==\d+(\.\d+)+", torch)
    assert lock_gpu.pins(APP / "requirements/torch.txt")["torch"].startswith(torch.removeprefix("torch==") + "+cu")
    assert f"--require-hashes {index} -r /tmp/req/torch.txt" in (APP / "Dockerfile").read_text()


def test_every_package_is_pinned_with_one_hash():
    for lock in ("torch.txt", "gpu.txt"):
        lines = (APP / "requirements" / lock).read_text().splitlines()[1:]
        assert lines
        lines = [line for line in lines if not line.startswith(lock_gpu.NEEDS)]
        for pin, digest in zip(lines[::2], lines[1::2]):
            assert re.fullmatch(r"[a-z0-9-]+(==[^\s;]+| @ https://\S+\.whl) \\", pin) and re.fullmatch(r"    --hash=sha256:[0-9a-f]{64}", digest)


def test_a_changed_gpu_extra_or_pytorch_asks_for_new_locks(copy):
    _change(copy / "pyproject.toml", '"sentencepiece"', '"sentencepiece>=0.2"')
    assert lock_gpu.problems() == ["requirements/gpu.txt was made from other requirements"]
    _change(copy / "requirements/torch.in", "torch==", "torch>=")
    assert len(lock_gpu.problems()) == 2


def test_a_package_moved_into_the_images_lock_asks_for_new_locks(copy):
    with (copy / "requirements/image.txt").open("a") as f:
        f.write("sentencepiece==0.0.1 \\\n    --hash=sha256:0\n")
    assert lock_gpu.problems() == ["requirements/gpu.txt repeats packages of the other locks: sentencepiece"]


@pytest.mark.parametrize("now", ["1.0", None])
def test_a_version_in_the_images_lock_that_the_gpu_packages_refuse_asks_for_new_locks(copy, now):
    """CI doesn't build the GPU image, so this would otherwise first fail in a release."""
    image = copy / "requirements/image.txt"
    old = lock_gpu.pins(image)["numpy"]
    _change(image, f"numpy=={old}", f"numpy=={now}" if now else "another==1.0")
    problems = lock_gpu.problems()
    assert problems and all(p.startswith("the GPU packages need numpy>=") and p.endswith(f"has {now or 'none'}")
                            for p in problems)


def test_what_packages_need_of_the_image_leaves_out_extras_and_other_systems():
    wants = {"requires_dist": ["NumPy>=1.17", "tqdm", "scipy>=1; extra == 'dev'", "httpx<1; sys_platform == 'win32'", "regex"]}
    assert lock_gpu.needs([wants], {"numpy": "2", "tqdm": "4", "scipy": "1", "httpx": "0.27"}) == ["numpy>=1.17", "tqdm"]


def test_a_failed_download_doesnt_let_the_versions_go(monkeypatch):
    failed = lock_gpu.subprocess.CompletedProcess([], 1, "", "ERROR: Could not connect")
    monkeypatch.setattr(lock_gpu.subprocess, "run", lambda *a, **kw: failed)
    with pytest.raises(SystemExit, match="Could not connect"):
        lock_gpu.resolve([], {})


def test_an_upgrade_leaves_pytorchs_layer_alone(copy, monkeypatch):
    written = []
    monkeypatch.setattr(lock_gpu.pip, "__version__", "26.3.1")
    monkeypatch.setattr(lock_gpu, "write", lambda lock, *a: written.append(lock))
    monkeypatch.setattr(lock_gpu.sys, "argv", ["lock_gpu.py", "--upgrade"])
    monkeypatch.setattr(lock_gpu.sys, "version_info", (3, 12, 0))
    monkeypatch.setattr(lock_gpu.platform, "machine", lambda: "x86_64")
    lock_gpu.main()
    assert written == ["gpu.txt"]
    _change(copy / "requirements/torch.in", "torch==2.14.1", "torch==2.15.0")
    lock_gpu.main()
    assert written == ["gpu.txt", "torch.txt", "gpu.txt"]


def test_versions_are_kept_unless_they_no_longer_fit(copy, monkeypatch, capsys):
    asked = []

    def wheel(name, version, **metadata):
        return {"metadata": {"name": name, "version": version, **metadata},
                "download_info": {"archive_info": {"hashes": {"sha256": "a" * 64}}}}

    def resolve(args, keep):
        asked.append(keep)
        if keep.get("transformers") == "1.0":
            raise ValueError("no versions fit")
        return [wheel("transformers", "9.0"), wheel("numpy", keep["numpy"])]

    monkeypatch.setattr(lock_gpu, "resolve", resolve)
    lock_gpu.write("gpu.txt", [], {"numpy": "2.0"}, {"transformers": "8.0"}, {"numpy"})
    assert asked == [{"transformers": "8.0", "numpy": "2.0"}]
    assert lock_gpu.pins(copy / "requirements/gpu.txt") == {"transformers": "9.0"}  # numpy is installed already
    asked.clear()
    lock_gpu.write("gpu.txt", [], {"numpy": "2.0"}, {"transformers": "1.0"}, {"numpy"})
    assert asked == [{"transformers": "1.0", "numpy": "2.0"}, {"numpy": "2.0"}]
    assert "resolved anew" in capsys.readouterr().err


def test_the_gpu_images_setuptools_is_one_without_known_vulnerabilities():
    """PyTorch's own index stops at one with them, so it comes from PyPI (#351). Where PyTorch caps it below the one in
    image.txt, gpu.txt puts PyTorch's back; without a cap both are the same (#363)."""
    torch, gpu = (lock_gpu.pins(APP / "requirements" / f) for f in ("torch.txt", "gpu.txt"))
    image = lock_gpu.pins(APP / "requirements" / "image.txt")
    assert gpu.get("setuptools", image["setuptools"]) == torch["setuptools"]
    assert tuple(map(int, torch["setuptools"].split("."))) >= (84, 1, 0)
    assert "\nsetuptools @ https://files.pythonhosted.org/" in (APP / "requirements/torch.txt").read_text()


def test_pytorchs_setuptools_comes_from_pypi_within_its_cap(copy, monkeypatch):
    asked = []

    def wheel(name, version, *wants):
        return {"metadata": {"name": name, "version": version, "requires_dist": list(wants)},
                "download_info": {"url": f"https://example.org/{name}-{version}-py3-none-any.whl",
                                  "archive_info": {"hashes": {"sha256": "a" * 64}}}}

    def resolve(args, keep):
        asked.append(args)
        if len(asked) == 1:
            return [wheel("torch", "2.14.1+cu132", "setuptools<82", "sympy"), wheel("setuptools", "78.1.0"), wheel("sympy", "1.0")]
        return [wheel("setuptools", "81.0.0")]

    monkeypatch.setattr(lock_gpu, "resolve", resolve)
    lock_gpu.write("torch.txt", lock_gpu.torch_in_args(), {}, {})
    assert asked == [["--index-url", "https://download.pytorch.org/whl/cu132", "torch==2.14.1"], ["setuptools<82"]]
    lock = copy / "requirements/torch.txt"
    assert lock_gpu.pins(lock) == {"torch": "2.14.1+cu132", "setuptools": "81.0.0", "sympy": "1.0"}
    assert "\nsetuptools @ https://example.org/setuptools-81.0.0-py3-none-any.whl \\\n    --hash=sha256:" in lock.read_text()


@pytest.mark.parametrize("hashed", [True, False])
def test_a_package_pytorchs_index_gives_no_hash_for_comes_from_pypi(copy, monkeypatch, hashed):
    """At the same version, by address, with the hash PyPI gives (#363). setuptools is chosen by its cap instead."""
    def wheel(name, version, sha=None):
        return {"metadata": {"name": name, "version": version},
                "download_info": {"url": f"https://example.org/{name}-{version}-py3-none-any.whl",
                                  "archive_info": {"hashes": {"sha256": sha}} if sha else {}}}

    asked = []

    def resolve(args, keep):
        asked.append(args)
        if len(asked) == 1:
            return [wheel("torch", "2.14.1", "a" * 64), wheel("Jinja2", "3.1.6"), wheel("setuptools", "78.1.0", "d" * 64 if hashed else None)]
        return [wheel("jinja2", "3.1.6", "b" * 64), wheel("markupsafe", "3.0.3", "c" * 64)]

    monkeypatch.setattr(lock_gpu, "resolve", resolve)
    lock_gpu.write("torch.txt", ["torch"], {}, {}, without={"setuptools"})
    assert asked == [["torch"], ["jinja2==3.1.6"]]
    lock = (copy / "requirements/torch.txt").read_text()
    assert f"\njinja2 @ https://example.org/jinja2-3.1.6-py3-none-any.whl \\\n    --hash=sha256:{'b' * 64}" in lock
    assert "markupsafe" not in lock and "\ntorch==2.14.1 " in lock


def test_everything_the_images_install_comes_from_the_locks():
    """Each install checks hashes, apart from the app itself, which brings nothing with it (#351)."""
    steps = re.sub(r"\\\n\s*", "", re.sub(r"^#.*\n", "", (APP / "Dockerfile").read_text(), flags=re.M))
    commands = [c.strip() for run in re.findall(r"^RUN (.*)", steps, re.M) for c in run.split("&&")]
    installs = [c for c in commands if re.search(r"\b(install|download|pip|apt|apt-get|curl|wget)\b", c)]
    torch = "pip install --require-hashes --index-url https://download.pytorch.org/whl/cu132 -r /tmp/req/torch.txt"
    image, gpu, models = (f"pip install --require-hashes -r /tmp/req/{f}.txt" for f in ("image", "gpu", "models"))
    assert installs == [image, models, torch, image, gpu, models, "pip install --no-deps .", "pip install --no-deps ."]
    assert not re.search(r"^ADD ", steps, re.M)


def test_an_older_pip_makes_no_locks(monkeypatch):
    """It gives a hash the index doesn't, so the same requirements would make another torch.txt (#363)."""
    monkeypatch.setattr(lock_gpu.sys, "argv", ["lock_gpu.py"])
    monkeypatch.setattr(lock_gpu.sys, "version_info", (3, 12, 0))
    monkeypatch.setattr(lock_gpu.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(lock_gpu.pip, "__version__", "25.0.1")
    monkeypatch.setattr(lock_gpu, "write", lambda *a, **kw: pytest.fail("wrote a lock"))
    with pytest.raises(SystemExit, match="need pip 26.3.1 or later, and this is 25.0.1"):
        lock_gpu.main()
    pinned = (APP / "tools" / "lock.sh").read_text()
    assert f'PIP="pip=={".".join(map(str, lock_gpu.OLDEST_PIP))}"' in pinned and "'$PIP' '$PIP_TOOLS'" in pinned
