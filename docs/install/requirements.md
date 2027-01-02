# Requirements

What a machine needs to run tealeaves. When yours has it, go on to [installing](install.md).

- **Docker** Engine 26 or later, with Compose 2.30 or later (`docker compose version`). The compose file mounts single
    files out of a volume, and older versions can't do that.
- **An amd64 (x86-64) machine.** The images aren't built for arm64.
- **A place for a large language model to run**, for summaries, ratings and Ask only. The bundled Ollama wants an NVIDIA graphics
    card to be fast enough: a GTX 16, an RTX 20 or newer, with driver 580 or later. A model server you already have, on this
    machine or another, works too. Search by meaning needs only a small model, which runs on the processor.
    [Four ways to set up](setups.md) says what each one needs and what works without a model.
- **Memory:** 8 GB free for tealeaves itself. On an archive of about 800,000 messages the services used about 5 GB
    together, and the worker's own peak was just under 6 GB. Models that don't fit on the GPU need more.
- **GPU memory:** a 14B reading model at the default context length used about 10 GB, so a 16 GB card has room for it,
    the mood model and the search model. A second reading model is only loaded for a [model comparison](tuning-models.md#compare-two-models).
    A card with 8 GB needs [a smaller reading model](setups.md#a-card-with-8-gb).
- **Disk:** the images are about 5 GB to download, or about 9 GB with the bundled Ollama, and take roughly twice that
    unpacked. The bundled Ollama's two models are about 10 GB more, or about 1 GB for
    the search model alone. The database of those 800,000 messages was about 600 MB.
- **Internet access** for the downloads. [Every outside connection](../reference/privacy.md#every-outside-connection) lists
    what tealeaves connects to, and when.

## Indexing by meaning

The search model reads all your messages once, a few at a time, and then only new ones. Lines that stand in five or more
conversations are left out, and looking for those is about a tenth of the time on a graphics card. Measured with bge-m3 in the bundled
Ollama, on invented messages:

| | 800,000 messages | 1.5 million |
| --- | --- | --- |
| RTX 3070 Ti, 8 GB | about 30 minutes | about 50 minutes |
| Processor with six cores (Ryzen 5 5600), otherwise idle | about 4.5 hours | about 8 hours |
| Disk | about 360 MB | about 670 MB |

On a processor that is busy with something else it took up to seven times as long. Other model jobs go first, so the index
waits while summaries are queued. With `analysis.model_slots` above 1 it can run beside the last of them. It starts by itself when the bundled Ollama, or one of your own, has the search model on a
graphics card. Otherwise press **Start** in Settings, Models. The page then says about how long the rest takes, and **Stop**
keeps what is done. With a model server other than Ollama, tealeaves can't tell whether there is a card, so you press it too.

The memory and database figures in the list come from one install (0.11.0), so take them as a guide.

**Next:** [choose a setup](setups.md), then [install it](install.md).
