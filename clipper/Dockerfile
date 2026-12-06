# Image du serveur Clipper (Railway, ou tout hébergeur qui accepte un Dockerfile).
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

# Deno : moteur JavaScript dont yt-dlp a besoin pour lire YouTube.
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

WORKDIR /app
COPY pyproject.toml ./
COPY clipper ./clipper
COPY prompts ./prompts
COPY config.yaml ./
RUN pip install --no-cache-dir .

# Mode serveur : données sur le disque persistant monté en /data.
ENV CLIPPER_SERVER=1 \
    CLIPPER_DATA_DIR=/data \
    CLIPPER_CONFIG=/app/config.yaml \
    PYTHONUNBUFFERED=1

CMD ["clipper", "serve"]
