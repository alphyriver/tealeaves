# One image for every service. TARGET=gpu adds PyTorch (CUDA 12.8 wheels, needed for RTX 50-series cards)
# and transformers for the sentiment model; the default image runs everything else.
#
# Layers run from what changes least to what changes most (#58): the Python base, then (GPU image only) PyTorch,
# then the dependencies at the versions and hashes in requirements/image.txt (#33, written by tools/lock.sh), then
# the app's code, then the commit it was built from. A release that changes only app code then shares every layer
# but the last few small ones with the release before, as long as the build is reproducible: the release workflows
# set SOURCE_DATE_EPOCH and rewrite-timestamp, so a layer with the same files gets the same digest even though they
# build without a cache. The lock keeps the dependency layer's files the same until the lock itself changes.

# The GPU extra alone, without the version that changes with every release. It isn't locked yet: PyTorch and
# transformers move together with the CUDA wheels (docs/releasing.md).
FROM python:3.12-slim AS reqs
WORKDIR /src
COPY pyproject.toml ./
RUN python -c "import tomllib, pathlib; x = tomllib.load(open('pyproject.toml', 'rb'))['project']['optional-dependencies']; \
out = pathlib.Path('/req'); out.mkdir(); (out / 'gpu.txt').write_text('\n'.join(x['gpu']) + '\n')"

FROM python:3.12-slim AS python
# With SOURCE_DATE_EPOCH set (each stage declares it, as build args don't cross stages), pip writes hash-based .pyc
# files, so an install of the same packages gives the same bytes. Unset in a plain local build: nothing changes.
ARG SOURCE_DATE_EPOCH
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HF_HOME=/models/hf \
    TLDEXTRACT_CACHE=/home/app/.cache/tldextract
RUN useradd -m -u 10001 app && mkdir -p /data/inbox /models && chown -R app /data /models
WORKDIR /app

FROM python AS deps
ARG SOURCE_DATE_EPOCH
COPY requirements/image.txt /tmp/req/
RUN pip install --require-hashes -r /tmp/req/image.txt \
 && python -m spacy download en_core_web_sm \
 && python -m spacy download zh_core_web_sm
USER app
# Presidio's URL check needs the public suffix list; fetch it once now so it never fetches at run time.
RUN python -c "import tldextract; tldextract.extract('example.com')"
USER root

# PyTorch first, on the Python base alone, so its 7 GB layer depends only on the PyTorch version (#58).
FROM python AS gpu-deps
ARG SOURCE_DATE_EPOCH
RUN pip install --index-url https://download.pytorch.org/whl/cu128 "torch>=2.7"
COPY requirements/image.txt /tmp/req/
COPY --from=reqs /req/gpu.txt /tmp/req/
RUN pip install --require-hashes -r /tmp/req/image.txt \
 && pip install -r /tmp/req/gpu.txt \
 && python -m spacy download en_core_web_sm \
 && python -m spacy download zh_core_web_sm
USER app
RUN python -c "import tldextract; tldextract.extract('example.com')"
USER root

# The app's code and the commit last: these are the only layers a code change touches.
FROM deps AS base
ARG SOURCE_DATE_EPOCH
COPY pyproject.toml ./
COPY tests/anonymiser_testset.jsonl ./tests/
COPY tealeaves ./tealeaves
RUN pip install --no-deps .
# The git commit the image is built from, recorded on every analysis run. Build with
#   TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build
ARG TEALEAVES_COMMIT=unknown
ENV TEALEAVES_COMMIT=${TEALEAVES_COMMIT}
USER app

FROM gpu-deps AS gpu
ARG SOURCE_DATE_EPOCH
COPY pyproject.toml ./
COPY tests/anonymiser_testset.jsonl ./tests/
COPY tealeaves ./tealeaves
RUN pip install --no-deps .
ARG TEALEAVES_COMMIT=unknown
ENV TEALEAVES_COMMIT=${TEALEAVES_COMMIT}
USER app
