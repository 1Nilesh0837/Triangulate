FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    make \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir uv

WORKDIR /workspace

COPY pyproject.toml README.md Makefile .env.example ./
COPY config ./config
COPY src ./src
COPY adapters ./adapters
COPY tests ./tests
COPY docs ./docs

RUN uv pip install --system -e ".[dev]"

ENTRYPOINT ["triangulate"]
CMD ["--help"]
