# tealeaves

A self-hosted tool for studying my own chat history: who I talk to, how, and how that changes over time. It imports Telegram exports, computes conversation metrics, runs summaries and ratings on a local model, and shows the results in Grafana. Claude can query it through MCP and only ever sees pseudonymised data.

The aim is to measure things that published research supports, check them against ground truth, and keep every result reproducible.

## Status

**Telegram proof of concept: built.**

- Works end to end on a synthetic export (14,149 messages): import, sessions, stats, rollups, metric push, local LLM jobs against a stand-in model, anonymiser, Claude approvals, MCP and dashboards.
- Not yet run on the home server's GPU, with real models, or on a real Telegram export, so summary and rating quality are unknown.
- Nothing has been checked against ground truth yet.

Details: [stock-take](docs/stock-take.md).

## Quick start

On a server with Docker and the NVIDIA container toolkit, with its `nvidia` runtime registered (`sudo nvidia-ctk runtime configure --runtime=docker`):

```bash
cd app
sudo bash tools/make_secrets.sh
sudo mkdir -p data/inbox && sudo chown -R 10001:10001 data
cp config/config.example.yaml config/config.yaml
TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build   # each analysis run records this commit
docker compose --profile ollama up -d   # add --profile obs for a bundled VictoriaMetrics and Grafana
docker compose exec ollama ollama pull qwen2.5:14b
docker compose exec ollama ollama pull qwen3:14b
docker compose exec ollama ollama pull bge-m3
```

Already run a model server (llama.cpp, vLLM, anything OpenAI-compatible)? Leave out `--profile ollama` and the pulls, and point LiteLLM at yours: see [app/README.md](app/README.md#your-own-model-server).

Rather pull a released image than build? See [running a release](docs/releasing.md#running-a-release-on-the-server).

Then export your Telegram history from Telegram Desktop as machine-readable JSON, drop `result.json` (or the export's zip) into `app/data/inbox/`, and open `http://127.0.0.1:8080` to pick who to track. Full steps, Grafana setup and the MCP connection are in [app/README.md](app/README.md).

## Privacy

- Message text never leaves the server.
- Anything sent to Claude is pseudonymised (names, Singapore phone and ID numbers, addresses, places, organisations), held for approval the first time, and logged.
- Grafana's database role can't read message text.
- Anyone can be forgotten completely.
- Ratings never touch health, sexuality, religion or politics, and nothing is diagnostic.

More in [privacy and anonymisation](docs/privacy.md).

## Docs

| Doc | What it covers |
|---|---|
| [Architecture](docs/architecture.md) | How the containers and data fit together |
| [Metrics reference](docs/metrics-reference.md) | Every metric and rating, the research behind it, and how far to trust it |
| [Privacy and anonymisation](docs/privacy.md) | What can leave the server and how |
| [Stock-take](docs/stock-take.md) | What's built, what's missing, what's untested |
| [Releasing](docs/releasing.md) | How versions, images and GitHub releases are made, and how to run a released image |
| [Release notes](CHANGELOG.md) | What each release changed |
| [Design changelog](docs/CHANGELOG.md) | Dated history of the design docs |

Dated snapshots of the design doc and draft architecture are in `docs/` too.

## Roadmap

The roadmap lives in the [milestones](https://github.com/alphyriver/tealeaves/milestones). Each one has a tracking issue that gives the order of the work and a decisions log.

| Milestone | What it brings | Plan |
|---|---|---|
| 0.7.0 | Faster and just as accurate, with more metrics: run provenance, a token budget, one model switch, retrieval, your ratings | [#5](https://github.com/alphyriver/tealeaves/issues/5) |
| 0.8.0 | Analysis and trust: the anonymiser gate, sign-in and hardening, backups, MCP summaries and search, an outside model with your own key | [#10](https://github.com/alphyriver/tealeaves/issues/10) |
| 0.9.0 | The second round of metrics: run export, formality, emotions | [#14](https://github.com/alphyriver/tealeaves/issues/14) |
| 1.0.0 | The first release, Telegram only: install and upgrade docs, an end-to-end release check, a security review | [#31](https://github.com/alphyriver/tealeaves/issues/31) |
| 1.1.0 | More sources: WhatsApp, Instagram, one person across sources, an n8n webhook | |
| Later | Voice notes and calls, the social graph, relationship tagging, social deduction game videos | |

Done so far: analysis-run records, Chinese function words and the daily mood check-in.
