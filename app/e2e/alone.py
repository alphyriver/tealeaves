"""Whether each page of the browser checks is the same whichever pages came before it (#597): the server is asked for all of them
in order and then in reverse, and gives the same page both times. A page that depends on another one's setup would come out
differently once they are taken in another order, side by side or alone, and its picture would seem to have changed. What a
reader does on a page (arrange) isn't part of it. It takes about four minutes.

    python -m e2e.alone            # needs DATABASE_URL, an empty database that it may fill; no browser
"""
from __future__ import annotations

import difflib
import sys

import httpx

from e2e.screenshots import pages, prepare, start


def ask(client: httpx.Client, seeded: dict, port: int, sessions: dict, path: str, setup: dict) -> tuple[bool, str]:
    """Whether the page answers as it should, and what it holds."""
    path = prepare(seeded, port, path, setup)
    who = setup.get("session", "admin")
    answer = client.get(path, headers={"cookie": f"tl_session={sessions[who]}"} if who else {})
    return answer.status_code == setup.get("answers", 200), f"HTTP {answer.status_code}\n{answer.text}"


def main() -> int:
    seeded, port, server, sessions = start()
    listed = pages(seeded)
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60, follow_redirects=True) as client:
        first = {name: ask(client, seeded, port, sessions, path, setup) for name, path, setup in listed}
        differ = wrong = 0
        for name, path, setup in reversed(listed):
            (right, now), (_, before) = ask(client, seeded, port, sessions, path, setup), first[name]
            if not right:
                wrong += 1
                print(f"{name} answers {now.splitlines()[0]}")
            if now != before:
                differ += 1
                lines = [x[:200] for x in difflib.unified_diff(before.splitlines(), now.splitlines(), lineterm="", n=0)
                         if x[:1] in "+-" and x[:3] not in ("---", "+++")]
                print(f"{name} comes out differently after other pages:", *lines[:6], sep="\n    ")
    server.should_exit = True
    print(f"{len(listed)} pages, {differ} that depend on the pages before them, {wrong} that don't answer as they should")
    return 1 if differ or wrong else 0


if __name__ == "__main__":
    sys.exit(main())
