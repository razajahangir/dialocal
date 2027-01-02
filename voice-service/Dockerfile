FROM python:3.12-slim AS runtime

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/models/huggingface \
    HF_HUB_DISABLE_TELEMETRY=1 \
    ORT_DISABLE_TELEMETRY=1 \
    DO_NOT_TRACK=1 \
    STT_MODEL_DIR=/models/whisper

WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
COPY prompts ./prompts
# COPY keeps the host's file modes. With a strict umask (077) voicesvc could not read these files.
RUN chmod -R go+rX app prompts pyproject.toml uv.lock

# /models is a Docker volume (model files download once and survive rebuilds).
RUN useradd --system --no-create-home voicesvc \
 && mkdir -p /models/whisper /models/huggingface \
 && chown -R voicesvc:voicesvc /models
USER voicesvc

EXPOSE 9092 8080
# start-period is long because the first start downloads the Whisper model.
HEALTHCHECK --interval=10s --timeout=3s --start-period=600s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"HTTP_BIND_PORT\",\"8080\")}/health', timeout=2)"

CMD ["python", "-m", "app"]

# ---------- test image: same environment + pytest + tests ----------
FROM runtime AS test
USER root
RUN uv sync --frozen --no-install-project
COPY tests ./tests
RUN chmod -R go+rX tests
USER voicesvc
CMD ["pytest", "-v", "-p", "no:cacheprovider", "-s"]
