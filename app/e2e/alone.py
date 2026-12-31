"""Whether each page of the browser checks is the same whichever pages came before it (#597): the server is asked for all of them
in order and then in reverse, and gives the same page both times. A page that depends on another one's setup would come out
differently once they are taken in another order, side by side or alone, and its picture would seem to have changed.

    python -m e2e.alone            # needs DATABASE_URL, an empty database that it may fill; no browser
"""
from __future__ import annotations

import difflib
import sys

import httpx

from e2e.screenshots import pages, prepare, start


def ask(client: httpx.Client, seeded: dict, port: int, sessions: dict, path: str, setup: dict) -> str:
    path = prepare(seeded, port, path, setup)
    who = setup.get("session", "admin")
    answer = client.get(path, headers={"cookie": f"tl_session={sessions[who]}"} if who else {})
    return f"{answer.status_code}\n{answer.text}"


def main() -> int:
    seeded, port, server, sessions = start()
    listed = pages(seeded)
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60, follow_redirects=True) as client:
        first = {name: ask(client, seeded, port, sessions, path, setup) for name, path, setup in listed}
        differ = 0
        for name, path, setup in reversed(listed):
            now = ask(client, seeded, port, sessions, path, setup)
            if now != first[name]:
                differ += 1
                lines = [x[:200] for x in difflib.unified_diff(first[name].splitlines(), now.splitlines(), lineterm="", n=0)
                         if x[:1] in "+-" and x[:3] not in ("---", "+++")]
                print(f"{name} comes out differently after other pages:", *lines[:6], sep="\n    ")
    server.should_exit = True
    print(f"{len(listed)} pages, {differ} that depend on the pages before them")
    return 1 if differ else 0


if __name__ == "__main__":
    sys.exit(main())
