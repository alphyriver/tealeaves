# Developing tealeaves

How to set up the code, run the tests and take the screenshots. How the parts fit together is in the
[architecture](architecture.md), and how a change becomes a release in [releasing](releasing.md). Run every command from the
`app` folder.

## Setup

```bash
python -m venv .venv && . .venv/bin/activate && pip install -e ".[test]"
python tools/build_dashboards.py         # regenerate grafana/dashboards/*.json
python -m tealeaves synth --out /tmp/synth.json
```

The images and CI install the packages pinned, with hashes, in `requirements/image.txt` and
`requirements/test.txt`. The images also install the spaCy models in `models.txt`, and the GPU image the packages in
`torch.txt` and `gpu.txt`. After changing a dependency in `pyproject.toml`, run `bash tools/lock.sh` and commit
`requirements/` with it; CI fails if the lock files don't match. `bash tools/lock.sh --upgrade` moves every pin
to the newest version `pyproject.toml` allows; PyTorch's own version is in `requirements/torch.in`. Without Python 3.12 it resolves inside `python:3.12-slim` with Docker.

## Tests

Many tests need a database: Postgres 19 with pgvector, the same image and settings CI uses. The tests empty
every table in it, so give them a throwaway container, never the one with your chats:

```bash
docker run -d --name tealeaves-test -p 5432:5432 \
  -e POSTGRES_USER=tealeaves -e POSTGRES_PASSWORD=tealeaves -e POSTGRES_DB=tealeaves \
  pgvector/pgvector:1.0.0-pg19
export DATABASE_URL=postgresql://tealeaves:tealeaves@localhost:5432/tealeaves
python tools/run_tests.py   # what CI runs: four shards, each with a database of its own; fails below 90% coverage
python -m pytest tests/test_ask.py   # one file
```

Without `DATABASE_URL` the database tests skip themselves: the run still passes, but it tests less and reports
lower coverage than CI. CI uses Python 3.12, the Dockerfile's version.

## Screenshots and browser checks

Screenshots of every page on the demo seed (invented people only), at 1280px and 390px wide unless
another page's picture shows the same, as the Screenshots workflow takes them for each pull request. They also empty the database:

```bash
pip install -e ".[e2e]" && python -m playwright install --with-deps chromium
python -m e2e.screenshots --out screenshots
```

The workflow saves only the pictures that differ from `main`'s, so a page that didn't change has to give the same picture
each time. `e2e/clock.py` holds the clock still for that: the app and its database are at one moment for the whole run. What
else differs by chance on a page, such as a random value or an order that isn't settled, needs a fixed stand-in in
`e2e/screenshots.py`. A page that is listed as changed on pull requests that never touched it is the sign of one. A few pixels that are a shade lighter on another machine don't count (`e2e/unchanged.py`).
They are saved as lossless WebP (`e2e/smaller.py`), about a third of a PNG's size, as every one of them is kept for good.

Each page starts from the demo's seed again, whatever the page before it changed (`e2e/seed_again.py`). To check that no page depends on the ones before it, this asks the server for all of them in two orders. It needs no browser, takes about a minute and empties the database too:

```bash
python -m e2e.alone
```

The four pictures in the README are parts of such pages, from the demo: they are in `docs/assets/`. When one of those pages
changes, copy the workflow's `readme-<name>-desktop.png` over `<name>-light.png`, and `readme-<name>-dark-desktop.png` over
`<name>-dark.png`. The names are `overview`, `conversation`, `person` and `status`.

The same workflow then checks every page for contrast, names for tables and controls, use by keyboard alone, and
nothing wider than the screen from 320px up. It runs the rules of [axe-core](https://github.com/dequelabs/axe-core)
in the browser, so it needs that package's script:

```bash
npm pack axe-core@4.14.1 && tar -xzf axe-core-4.14.1.tgz package/axe.min.js
python -m e2e.accessibility --axe package/axe.min.js --only people chats   # leave out --only for every page
```

On GitHub both run on two machines, each with every other page. `--share 1/2` does the pages of the first here, and works for any number.
A pull request that changes only files in `docs/` or Markdown files at the top gets the docs website's check alone.

## The web app on the demo data

`tealeaves/demo.py` holds the demo's invented data. `python -m tealeaves demo` loads it into an empty database, and
`docker/docker-compose.demo.yml` runs that with released images. To see a change of your own, load it into a second throwaway
database and start the web app on it:

```bash
export DATABASE_URL=postgresql://tealeaves:tealeaves@localhost:5432/demo SECRETS_DIR=/tmp/demo-secrets
python -m tealeaves keys --dir "$SECRETS_DIR" && python -m tealeaves demo
python -m tealeaves api        # http://127.0.0.1:8080, with the password in $SECRETS_DIR/admin_password
```

## The backup and restore drill

`app/tools/check_backup.sh` runs a whole backup and restore on synthetic data, in throwaway containers. CI runs it on every pull request. It:

1. starts the Postgres image, applies the migrations, imports a synthetic export with embeddings, and forgets one of its people;
2. runs the backup service's `once` as uid 999 with only its two secrets and a key it has just made, and checks the daily and weekly files, that only uid 999 can read them, and the `done` row;
3. decrypts the file, restores it into a new database, and checks the row counts and the vector index against the original. The index of words has to come back empty, and to be the same as before once it is made again;
4. starts a second, empty Postgres from the image, as on a new server. It checks that the dashboards' role is there, runs `roles.sql` again, restores the backup in one transaction, and compares the row counts. Then it starts the app on it and checks four things. The dashboards' role reads the counts through its views. It is refused message text. Signing in as the admin shows the chats and their messages. An import adds new messages, doesn't bring back who was forgotten, and is refused with another `pseudonym.key`;
5. adds old copies and backs up again, and checks that only the newest 7 daily and 4 weekly are left;
6. leaves a half-written `.part` file and backs up again, and checks that it is gone;
7. starts the service itself, lets it make a nightly backup, and runs `once` beside it, as you would before an update;
8. checks that a night whose file can't be put in place, or whose folder can't be written, is recorded as failed with its reason, and that the copies stay as they were;
9. runs `once` without a key, and with a post-quantum key, and checks that each try is recorded as failed and no file is written.

Run it from `app/` with docker and the app installed: `bash tools/check_backup.sh`.

## The Postgres image

`app/tools/check_postgres_image.sh` starts the image with the container flags of a hardened deploy: as a new install, on its own
data, and on Postgres 16 data, which must stop it. CI runs it on every pull request, before the backup and restore drill. Run it
from `app/` with docker and the app installed.

## Without a model server

`tests/fake_ollama.py` is a stand-in for Ollama used by the end-to-end test (start the stack
with `--profile ollama`, or point LiteLLM at the stand-in).

## Docs

The docs are sorted by who reads them, and `docs/README.md` lists every page, for people reading on GitHub:

- `index.md`, the quick start, and `help.md` are for someone new, and `using/` has a page for each thing the app does.
- `install/` and `guides/` are for someone running tealeaves. Nobody using or running it needs a page under `developer/`.
- `reference/` says exactly what the app does and promises. Tests compare parts of it with the code.
- `developer/` is for changing the code, and `developer/history/` for what is no longer current.

The menu of the website, and the lists in `docs/README.md`, go by what a reader wants to do, not by folder. So a page can change its
place in the menu without a new address.

The website opens on the quick start. `exclude_docs` in `zensical.toml` keeps `docs/README.md` out of it, as both would have the front
address, and `developer/history/`, which the search would show beside today's pages. The strict build fails on a link to either. `docs/_redirects` is for Cloudflare Pages, for an address that changed.

Ten rules for a page:

1. It answers one question, and its first sentence says which.
2. What most people need comes first. Exceptions come last, or on a page of their own.
3. Steps are numbered, as a list or, on the quick start, as headings. Each says what to do, then what you should see.
4. It has up to about 1,000 words. Split a longer one, except a reference list.
5. A page in `using/` has the same parts each time: what it is for, where it is, how to use it, what it needs, how far to trust it.
6. Features have the names that they have in the app's menu.
7. It has one picture where that saves words, in light and dark, with alt text, from the demo's invented data.
8. A note box is only for something that can lose data, let something out or stop a step. At most two a page.
9. A command can be copied as it is, and example values are plainly examples.
10. It ends with where to go next.

They are also a website, <https://tealeaves.pages.dev/>, built with [Zensical](https://zensical.org/) from `zensical.toml`, with
its colours in `docs/assets/site.css` and its templates in `docs-site/`. To see it while you write, from the repository's folder:

```bash
python -m venv .venv-docs && .venv-docs/bin/pip install --require-hashes -r app/requirements/docs.txt
.venv-docs/bin/zensical serve             # http://localhost:8000
.venv-docs/bin/zensical build --strict    # what CI runs: fails on a broken link
```

That makes the pages of "Next", with only the last release in the version menu. `python3 app/tools/docs_site.py config main` (or a
release's tag) writes the settings of a website as it is published, for `zensical build -f`. See [Releasing](releasing.md#the-docs-website).

A picture is written twice, one line under the other: the light one with `#gh-light-mode-only` at the end of its address, the dark one with
`#gh-dark-mode-only`. GitHub and the website then show the one that fits. A `<picture>` can't follow the website's own
light and dark switch, so use it only for the logo, which the website hides.

Two things look right on GitHub and wrong on the website, so a test looks for them. What belongs to a list item is indented by
four spaces a level, and a blank line comes before a list. A link out of `docs/` has the file's address on GitHub. A new page goes
in a menu in `zensical.toml`, and nothing on the website may load from another site. A quote, `> **What can go wrong.** ...`, is
a box there: only for a warning (lost data, something let out, a step that stops) or a note that a page is no longer current.

`tests/test_docs.py` fails when a link or a path to a docs page in the code leads nowhere, when a page isn't listed, and when a
setting in `docker/docker-compose.yml` is missing from the install guide or `docker/example.env`. Descriptions are generic: name a
product only where the reader needs its name, and use example values such as `example.com`.
