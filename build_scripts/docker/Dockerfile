# Debian, not Alpine: fugashi has no ready-made build for Alpine's musl, nor
# Alpine the MeCab it would take to build it.
FROM python:3.13-slim-trixie

# "cuda" adds the AI add-on (karaoke tracks from ordinary songs) for NVIDIA cards.
ARG EXTRA=""

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/

# Copy static ffmpeg binaries. 7.0 is a bit old, but significantly smaller while supporting librubberband
COPY --from=mwader/static-ffmpeg:7.0 /ffprobe /ffmpeg /usr/local/bin/

# yt-dlp needs a JavaScript runtime, newer than Debian's own.
COPY --from=node:24-trixie-slim /usr/local/bin/node /usr/local/bin/

# libatomic1: node needs it on arm64
RUN apt-get update && \
    apt-get install -y --no-install-recommends curl tzdata libatomic1 && \
    rm -rf /var/lib/apt/lists/*

# The folders must exist for their volumes to belong to the user.
RUN useradd --create-home --uid 1000 ganja && \
    mkdir -p /app/ganja-songs /home/ganja/.ganja && \
    chown ganja:ganja /app/ganja-songs /home/ganja/.ganja && \
    chmod 775 /home/ganja

ENV UV_NO_CACHE=1 UV_PYTHON_DOWNLOADS=never
ENV VIRTUAL_ENV=/app/.venv
ENV PATH="/app/.venv/bin:$PATH"

# The dependencies first, for this slow layer to be cached. pip is what yt-dlp
# upgrades itself with, so the group that entrypoint.sh runs in may write here:
# set in this same step, as changing files in a later one stores them twice.
# gcc is for one of the add-on's libraries, which has no ready-made build.
COPY pyproject.toml uv.lock ./
RUN if [ "$EXTRA" ]; then \
        apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev; \
    fi && \
    uv sync --frozen --no-default-groups --no-install-project ${EXTRA:+--extra $EXTRA} && \
    uv pip install pip && \
    if [ "$EXTRA" ]; then \
        apt-get purge -y --auto-remove gcc libc6-dev && rm -rf /var/lib/apt/lists/*; \
    fi && \
    chgrp -R ganja .venv && chmod -R g+w .venv

COPY docs ./docs
COPY ganja ./ganja
RUN uv pip install --no-deps .

COPY build_scripts/docker/entrypoint.sh /usr/local/bin/

ENV HOME=/home/ganja
# The user and group that own the songs and settings outside the container.
ENV PUID=1000 PGID=1000

VOLUME ["/app/ganja-songs", "/home/ganja/.ganja"]
EXPOSE 5555

HEALTHCHECK --interval=30s --timeout=3s --start-period=40s --retries=3 \
    CMD curl -f http://localhost:5555/ || exit 1

ENTRYPOINT ["entrypoint.sh"]
