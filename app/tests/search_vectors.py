"""What bge-m3 makes of the search's test set (#295), as CI has no model: the vectors of its conversations, of the demo's that they are hidden among, of
what is typed, and of the ordinary questions. search_vectors.json is made by tools/search_vectors.py, and has to be made again when a text of one
of these changes. Each vector is kept as 1,024 whole numbers from -127 to 127, which changes its direction by less than a hundredth."""
import base64
import hashlib
import json
from functools import lru_cache
from pathlib import Path

from tealeaves import passage_vectors as pv

FILE = Path(__file__).with_name("search_vectors.json")
PICTURES = ("bicycle shop", "computer trouble before a talk")  # what e2e/screenshots.py types


def key(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def packed(vector: list[float]) -> str:
    most = max(map(abs, vector))
    return base64.b64encode(bytes(round(127 * x / most) & 0xFF for x in vector)).decode()


@lru_cache(maxsize=1)
def _file() -> dict[str, str]:
    return json.loads(FILE.read_text(encoding="utf-8"))["vectors"]


def vector(text: str) -> list[float] | None:
    held = _file().get(key(text))
    return [float(b - 256 if b > 127 else b) for b in base64.b64decode(held)] if held else None


def texts(conn) -> dict[int, str]:
    """What the model would get of each passage that is indexed, by its id."""
    ids = [i for (i,) in conn.execute("SELECT id FROM passages ORDER BY id")]
    return {i: text for n in range(0, len(ids), 500) for i, text in pv._texts(conn, ids[n:n + 500]).items()}


def index(conn, model: int) -> list[str]:
    """Store the vectors as the worker's job does. Returns the texts that the file has none of."""
    said = texts(conn)
    pv.store_ordinary(conn, model, [vector(q) for q in pv.ORDINARY])
    pv._store(conn, model, {i: vector(text) if text else None for i, text in said.items()})
    return [text for text in said.values() if text and vector(text) is None]
