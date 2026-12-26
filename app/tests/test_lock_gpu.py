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
        assert lines and len(lines) % 2 == 0
        for pin, digest in zip(lines[::2], lines[1::2]):
            assert re.fullmatch(r"[a-z0-9-]+==[^\s;]+ \\", pin) and re.fullmatch(r"    --hash=sha256:[0-9a-f]{64}", digest)


def test_a_changed_gpu_extra_or_pytorch_asks_for_new_locks(copy):
    _change(copy / "pyproject.toml", '"sentencepiece"', '"sentencepiece>=0.2"')
    assert lock_gpu.problems() == ["requirements/gpu.txt was made from other requirements"]
    _change(copy / "requirements/torch.in", "torch==", "torch>=")
    assert len(lock_gpu.problems()) == 2


def test_a_package_moved_into_the_images_lock_asks_for_new_locks(copy):
    with (copy / "requirements/image.txt").open("a") as f:
        f.write("sentencepiece==0.0.1 \\\n    --hash=sha256:0\n")
    assert lock_gpu.problems() == ["requirements/gpu.txt repeats packages of the other locks: sentencepiece"]


def test_versions_are_kept_unless_they_no_longer_fit(copy, monkeypatch, capsys):
    asked = []

    def resolve(args, keep):
        asked.append(keep)
        if keep.get("transformers") == "1.0":
            raise ValueError("no versions fit")
        return {"transformers": ("9.0", "a" * 64), "numpy": (keep["numpy"], "b" * 64)}

    monkeypatch.setattr(lock_gpu, "resolve", resolve)
    lock_gpu.write("gpu.txt", [], {"numpy": "2.0"}, {"transformers": "8.0"}, {"numpy"})
    assert asked == [{"transformers": "8.0", "numpy": "2.0"}]
    assert lock_gpu.pins(copy / "requirements/gpu.txt") == {"transformers": "9.0"}  # numpy is installed already
    asked.clear()
    lock_gpu.write("gpu.txt", [], {"numpy": "2.0"}, {"transformers": "1.0"}, {"numpy"})
    assert asked == [{"transformers": "1.0", "numpy": "2.0"}, {"numpy": "2.0"}]
    assert "resolved anew" in capsys.readouterr().err


def test_pytorchs_setuptools_is_put_back_after_the_images():
    torch, gpu = (lock_gpu.pins(APP / "requirements" / f) for f in ("torch.txt", "gpu.txt"))
    assert gpu["setuptools"] == torch["setuptools"]


def test_the_images_install_nothing_unpinned():
    installs = re.findall(r"pip install [^\n]*", (APP / "Dockerfile").read_text())
    assert len(installs) == 6
    assert all("--require-hashes -r /tmp/req/" in i or i.startswith("pip install --no-deps .") or
               re.search(r"--require-hashes --index-url \S+ -r /tmp/req/torch\.txt", i) for i in installs)
