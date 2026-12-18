# One image for every service. TARGET=gpu adds PyTorch (CUDA 12.8 wheels, needed for RTX 50-series cards)
# and transformers for the sentiment model; the default image runs everything else.
FROM python:3.12-slim AS base
# The git commit the image is built from, recorded on every analysis run. Build with
#   TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build
ARG TEALEAVES_COMMIT=unknown
ENV TEALEAVES_COMMIT=${TEALEAVES_COMMIT} \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HF_HOME=/models/hf \
    TLDEXTRACT_CACHE=/home/app/.cache/tldextract
RUN useradd -m -u 10001 app && mkdir -p /data/inbox /models && chown -R app /data /models
WORKDIR /app
COPY pyproject.toml ./
COPY chatanalysis ./chatanalysis
COPY tests/anonymiser_testset.jsonl ./tests/
RUN pip install ".[nlp,telegram]" \
 && python -m spacy download en_core_web_sm \
 && python -m spacy download zh_core_web_sm
USER app
# Presidio's URL check needs the public suffix list; fetch it once now so it never fetches at run time.
RUN python -c "import tldextract; tldextract.extract('example.com')"

FROM base AS gpu
USER root
RUN pip install --index-url https://download.pytorch.org/whl/cu128 "torch>=2.7" \
 && pip install ".[gpu]"
USER app
