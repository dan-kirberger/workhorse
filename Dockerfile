# workhorse GPU worker. cu128 wheels are required for RTX 50-series (Blackwell, sm_120).
FROM pytorch/pytorch:2.8.0-cuda12.8-cudnn9-runtime

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/models \
    SAM2_BUILD_CUDA=0

RUN apt-get update && apt-get install -y --no-install-recommends git curl && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# Heavy, rarely-changing layer first. Pin the torch that ships with the image so nothing drags
# in a different CUDA build.
COPY requirements-gpu.txt .
RUN pip freeze | grep -iE '^(torch|torchvision|torchaudio)==' > /tmp/pins.txt \
 && pip install -c /tmp/pins.txt -r requirements-gpu.txt \
 && pip install -c /tmp/pins.txt --no-build-isolation "git+https://github.com/facebookresearch/sam2.git"

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install -c /tmp/pins.txt .

ARG WORKHORSE_VERSION=dev
ARG WORKHORSE_COMMIT=
ENV WORKHORSE_VERSION=${WORKHORSE_VERSION} \
    WORKHORSE_COMMIT=${WORKHORSE_COMMIT}

EXPOSE 8770
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD curl -fs localhost:8770/health || exit 1
CMD ["uvicorn", "workhorse.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8770"]
