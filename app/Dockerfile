# One image for every service. TARGET=gpu adds PyTorch (CUDA 13.2 wheels: GTX 16 or RTX 20 series or newer, driver 580 or later)
# and transformers for the sentiment model; the default image runs everything else.
#
# Layers run from what changes least to what changes most (#58): the Python base, then (GPU image only) PyTorch,
# then the dependencies and the spaCy models at the versions and hashes in requirements/ (#33, #351, written by
# tools/lock.sh), then the app's code, then the commit it was built from. A release that changes only app code then shares every layer
# but the last few small ones with the release before, as long as the build is reproducible: the release workflows
# set SOURCE_DATE_EPOCH and rewrite-timestamp, so a layer with the same files gets the same digest even though they
# build without a cache. The lock keeps the dependency layer's files the same until the lock itself changes.

FROM python:3.12-slim AS python
# With SOURCE_DATE_EPOCH set (each stage declares it, as build args don't cross stages), pip writes hash-based .pyc
# files, so an install of the same packages gives the same bytes. Unset in a plain local build: nothing changes.
ARG SOURCE_DATE_EPOCH
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HF_HOME=/models/hf
RUN useradd -m -u 10001 app && mkdir -p /data/inbox /models && chown -R app /data /models
WORKDIR /app

FROM python AS deps
ARG SOURCE_DATE_EPOCH
COPY requirements/image.txt requirements/models.txt /tmp/req/
RUN pip install --require-hashes -r /tmp/req/image.txt \
 && pip install --require-hashes -r /tmp/req/models.txt

# PyTorch first, on the Python base alone, so its 7 GB layer depends only on its own lock (#58, #161). Move it on
# purpose, in requirements/torch.in (docs/developer/releasing.md): the server pulls the whole layer when it changes.
FROM python AS gpu-deps
ARG SOURCE_DATE_EPOCH
COPY requirements/torch.txt /tmp/req/
RUN pip install --require-hashes --index-url https://download.pytorch.org/whl/cu132 -r /tmp/req/torch.txt
COPY requirements/image.txt requirements/gpu.txt requirements/models.txt /tmp/req/
RUN pip install --require-hashes -r /tmp/req/image.txt \
 && pip install --require-hashes -r /tmp/req/gpu.txt \
 && pip install --require-hashes -r /tmp/req/models.txt

# The app's code and the commit last: these are the only layers a code change touches. The licence and the notices go
# just before them, so a change to their text never moves PyTorch or the dependencies. LICENSE and THIRD_PARTY.md here
# and in postgres/ are copies of the ones at the top of the repository (tests/test_licence_in_images.py).
FROM deps AS base
ARG SOURCE_DATE_EPOCH
COPY LICENSE THIRD_PARTY.md /usr/share/licenses/tealeaves/
COPY pyproject.toml ./
COPY tests/anonymiser_testset.jsonl tests/names_by_language.jsonl tests/names_that_are_words.txt ./tests/
COPY tealeaves ./tealeaves
RUN pip install --no-deps .
# The git commit the image is built from, recorded on every analysis run. Build with
#   TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build
ARG TEALEAVES_COMMIT=unknown
ENV TEALEAVES_COMMIT=${TEALEAVES_COMMIT}
USER app

FROM gpu-deps AS gpu
ARG SOURCE_DATE_EPOCH
COPY LICENSE THIRD_PARTY.md /usr/share/licenses/tealeaves/
COPY pyproject.toml ./
COPY tests/anonymiser_testset.jsonl tests/names_by_language.jsonl tests/names_that_are_words.txt ./tests/
COPY tealeaves ./tealeaves
RUN pip install --no-deps .
ARG TEALEAVES_COMMIT=unknown
ENV TEALEAVES_COMMIT=${TEALEAVES_COMMIT}
USER app
