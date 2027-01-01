# Requirements

What a machine needs to run tealeaves. When yours has it, go on to [installing](install.md).

- **Docker** Engine 26 or later, with Compose 2.30 or later (`docker compose version`). The compose file mounts single
    files out of a volume, and older versions can't do that.
- **An amd64 (x86-64) machine.** The images aren't built for arm64.
- **A place for the language models to run**, for summaries and ratings only. The bundled Ollama wants an NVIDIA graphics
    card to be fast enough: a GTX 16, an RTX 20 or newer, with driver 580 or later. A model server you already have, on this
    machine or another, works too. [Three ways to set up](setups.md) says what each one needs and what works without a
    model.
- **Memory:** 8 GB free for tealeaves itself. On an archive of about 800,000 messages the services used about 5 GB
    together, and the worker's own peak was just under 6 GB. Models that don't fit on the GPU need more.
- **GPU memory:** a 14B reading model at the default context length used about 10 GB, so a 16 GB card has room for it,
    the mood model and the search model. A second reading model is only loaded for a [model comparison](tuning-models.md#compare-two-models).
    A card with 8 GB needs [a smaller reading model](setups.md#a-card-with-8-gb).
- **Disk:** the images are about 5 GB to download, or about 9 GB with the bundled Ollama, and take roughly twice that
    unpacked. The bundled Ollama's two models are about 10 GB more. The database of those 800,000 messages was about 600 MB.
- **Internet access** for the downloads. [Every outside connection](../reference/privacy.md#every-outside-connection) lists
    what tealeaves connects to, and when.

The memory and database figures come from one install (0.11.0), so take them as a guide.

**Next:** [choose a setup](setups.md), then [install it](install.md).
