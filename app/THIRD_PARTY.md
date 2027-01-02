# Third-party work

tealeaves is under the [GNU AGPL](LICENSE), version 3 or later. It includes, installs or downloads the work of others, which keeps its own licence. Checked on 27 December 2026.

## In this repository

| What | Used for | Licence |
|---|---|---|
| [Empath](https://github.com/Ejhfast/empath-client)'s word lists | Word categories | MIT, [notice](https://github.com/kissahq/tealeaves/blob/main/app/tealeaves/analysis/lexicons/EMPATH-LICENSE.txt) |
| [SCOWL](http://wordlist.aspell.net/)'s word lists | Common words that the anonymiser never takes for a name | SCOWL's own, with the notice at the top of [each](https://github.com/kissahq/tealeaves/blob/main/app/tealeaves/privacy/common_words.txt) [list](https://github.com/kissahq/tealeaves/blob/main/app/tealeaves/privacy/ordinary_words.txt) |
| [Newsreader](https://github.com/productiontype/Newsreader) | The font of the app, the docs and the logo | SIL Open Font License 1.1, [notice](https://github.com/kissahq/tealeaves/blob/main/app/tealeaves/api/static/fonts/OFL.txt) |
| [Figtree](https://github.com/erikdkennedy/figtree) | The text font of the docs website | SIL Open Font License 1.1, [notice](https://github.com/kissahq/tealeaves/blob/main/docs/assets/fonts/OFL-figtree.txt) |
| [htmx](https://github.com/bigskysoftware/htmx) 2.0.4 | Updating parts of a page | Zero-Clause BSD |

## In the images

The Python packages in [`app/requirements/`](https://github.com/kissahq/tealeaves/tree/main/app/requirements), and these language models:

| Model | Used for | Licence |
|---|---|---|
| [en_core_web_sm](https://github.com/explosion/spacy-models/releases/tag/en_core_web_sm-3.8.0), [zh_core_web_sm](https://github.com/explosion/spacy-models/releases/tag/zh_core_web_sm-3.8.0) and [xx_ent_wiki_sm](https://github.com/explosion/spacy-models/releases/tag/xx_ent_wiki_sm-3.8.0) 3.8.0 | Finding names in English, Chinese and other languages | MIT |

## Downloaded when you use them

These aren't part of tealeaves or its images. You download them from their publishers, under their terms.

| Model | Used for | Licence |
|---|---|---|
| [twitter-xlm-roberta-base-sentiment](https://huggingface.co/cardiffnlp/twitter-xlm-roberta-base-sentiment) | Mood | **None stated on its page.** The authors' [code](https://github.com/cardiffnlp/xlm-t) is under Apache 2.0 |
| [mdistilbert-base-formality-ranker](https://huggingface.co/s-nlp/mdistilbert-base-formality-ranker) | Formality, only if you turn it on | OpenRAIL++, which **limits what it may be used for** |
| [multilingual-emotion-classification](https://huggingface.co/tabularisai/multilingual-emotion-classification) | Emotions, only if you turn them on | MIT |
| [gliner2-multi-v1](https://huggingface.co/fastino/gliner2-multi-v1) | Finding names: a ready-made model to compare with, or to use in place of one you train | Apache 2.0 |
| [gliner_multi-v2.1](https://huggingface.co/urchade/gliner_multi-v2.1) | The same, from before it: only if you choose it | Apache 2.0 |
| [xlm-roberta-base](https://huggingface.co/FacebookAI/xlm-roberta-base) | What your own name-detection model is trained from | MIT |
| [Qwen2.5 14B Instruct](https://huggingface.co/Qwen/Qwen2.5-14B-Instruct) and [Qwen3 14B](https://huggingface.co/Qwen/Qwen3-14B) | The two readers | Apache 2.0 |
| [bge-m3](https://huggingface.co/BAAI/bge-m3) | Finding summaries close to a question | MIT |

The Compose file also starts other projects' images, such as Ollama, LiteLLM and VictoriaMetrics, each under its own licence.
