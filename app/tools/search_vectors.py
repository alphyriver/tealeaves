"""Make tests/search_vectors.json again, with the real bge-m3 (tests/search_vectors.py says what it is for).

    DATABASE_URL=... python tools/search_vectors.py http://127.0.0.1:11434     # an Ollama with bge-m3; empties that database

Run it from the app folder after a change to the test set, the demo's conversations, or what a passage's text is. Only invented text goes to the
model. tests/test_search_set.py then says whether the targets still hold.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

import httpx
from cryptography.fernet import Fernet

APP = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(APP), str(APP / "tests")]

import conftest  # noqa: E402
import demo_copy  # noqa: E402
import search_testset  # noqa: E402
import search_vectors  # noqa: E402

from tealeaves import db, passage_vectors  # noqa: E402


def main(ollama: str) -> None:
    os.environ["SECRETS_DIR"] = tempfile.mkdtemp()
    Path(os.environ["SECRETS_DIR"], "pseudonym.key").write_bytes(Fernet.generate_key())
    db.migrate()
    with db.connect() as conn:
        conftest.empty(conn)
        demo_copy.fill(conn, Path(tempfile.mkdtemp()))
        alone = search_vectors.texts(conn)  # the demo without the test set, for the pictures
        search_testset.store(conn)
        said = {t for t in (*alone.values(), *search_vectors.texts(conn).values()) if t}
    said = sorted({*said, *passage_vectors.ORDINARY, *search_vectors.PICTURES, *(q["typed"] for q in search_testset.QUESTIONS)})
    made = {}
    for n in range(0, len(said), 32):
        answer = httpx.post(f"{ollama}/api/embed", json={"model": "bge-m3", "input": said[n:n + 32]}, timeout=600).raise_for_status().json()
        made.update({search_vectors.key(t): search_vectors.packed(v) for t, v in zip(said[n:n + 32], answer["embeddings"], strict=True)})
    search_vectors.FILE.write_text(json.dumps({"about": "See search_vectors.py.", "model": "bge-m3", "vectors": dict(sorted(made.items()))}, indent=0) + "\n")
    print(f"{len(made)} vectors, {search_vectors.FILE.stat().st_size:,} bytes")


if __name__ == "__main__":
    main(sys.argv[1])
