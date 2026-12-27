# Findings, run exports and notebooks

Every count and every model job is saved as a run, with the code version, models, prompts and settings that made it. This
page is for looking at those numbers outside the app, and for keeping an honest record of what you expected to see.

## Write down what you expect first

Before you look at a run's numbers, open Findings and write the question, what you expect to find, and the run it is about.
Add what you found once you have looked. The question and the expectation can't be changed after they are saved, so each
entry shows what was expected before the data was opened. Entries are in the database, so they are backed up with the rest.
The dashboards' role can't read them.

## Export a run

1. Pin the run: open Findings, then See all runs, and press Pin. A pinned run keeps its figures and can be the baseline that
    later runs are compared with.
2. Press Export there or on the run's page, or run `docker compose exec worker python -m tealeaves export-run N`.

The files go to a folder named after the day the run started, such as `2026-01-31-run-12`, under `/data/runs`
(`exports.runs_dir`):

| File | What is in it |
| --- | --- |
| `rollups.parquet` | The run's figures |
| `findings.parquet` | Who and what each result is about, with the model and prompt version |
| `finding_values.parquet` | One row for each number, yes or no, or label from a fixed list in a result |
| `manifest.json` | The run, each file's rows and SHA-256, and how many values were left out |

Message text, quotes, evidence references, topic names and anything else a model wrote in its own words are never written.
Exporting again replaces the files. To copy them out:

```bash
docker compose cp api:/data/runs ./runs     # any install
ls data/runs                                # or, with app/docker-compose.yml, from app/
```

## Report notebooks

Two reports come with the app:

- `agreement` sets the local model against the [reviewing
    model](outside-models-and-mcp.md#checks-by-the-reviewing-model), for each metric a model makes.
- `stability` sets each metric against its own earlier and later halves, and trait ratings and topics against repeat passes.

```bash
docker compose exec api python -m tealeaves.notebooks.agreement
docker compose exec api python -m tealeaves.notebooks.stability
```

Each prints a Markdown report that names the run it is about. They sign in to the database only as `grafana_ro`, the
dashboards' role, which reads counts, labels and names but no text, and refuse any other connection.

They are percent-format scripts in [`app/tealeaves/notebooks` on GitHub](https://github.com/kissahq/tealeaves/tree/main/app/tealeaves/notebooks), so they also open as notebooks
in Jupyter or VS Code. From another machine, set `TEALEAVES_RO_URL` to that role's address.
