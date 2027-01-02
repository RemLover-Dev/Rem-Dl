# Rems Dl -- headless server image.
# This is the zero-setup option for Linux hosts: everything the app needs
# is inside the image, no Python / WebKitGTK / browser profile setup on the
# host. Native desktop builds (Windows .exe / Linux binary, published with
# GitHub Releases) remain the primary way to run the app as a real desktop
# application; this image is the fallback for servers and minimal distros.
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Rem-Dl" \
      org.opencontainers.image.licenses="GPL-3.0-only" \
      org.opencontainers.image.source="https://github.com/RemLover-Dev/Rem-Dl"

WORKDIR /app

# Docker needs an interface listener inside the container. Publish the host
# port on 127.0.0.1 for SSH-tunnel use; a strong token and host allowlist are
# mandatory before the app will start in this non-loopback container mode.
ENV REMS_HEADLESS=1 \
    PORT=5000 \
    REMS_HOST=0.0.0.0 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1
# Required at runtime (no defaults baked in): REMS_ACCESS_TOKEN (32+
# chars) and REMS_ALLOWED_HOSTS. Optional: REMS_BASE_PATH (subpath
# behind a proxy), REMS_TRUST_PROXY=1 (only behind a real proxy),
# REMS_ALLOW_LOCAL_EXT=1 (extension installs; off by default).

# ffmpeg/ffprobe: video thumbnails, hover-preview remuxes and 16-bit JXL
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates tini \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.docker.txt .
RUN pip install --no-cache-dir -r requirements.docker.txt

# Copy application code, web UI and icons. Runtime databases are volume-mounted; see .dockerignore.
COPY . .

# Run unprivileged. The mounted data dirs must be writable by UID 1000.
RUN useradd --create-home --uid 1000 app \
    && mkdir -p "/app/Rems Dl" /app/database \
    && chown -R app:app /app
USER app

# Expose port 5000 for Flask
EXPOSE 5000

# Login page answers 200 unauthenticated; Host must be allowlisted.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os,urllib.request; b=os.environ.get('REMS_BASE_PATH','').strip().strip('/'); path='/'+(b+'/' if b else ''); req=urllib.request.Request('http://127.0.0.1:'+os.environ.get('PORT','5000')+path, headers={'Host':'localhost'}); urllib.request.urlopen(req, timeout=4)" || exit 1

# Persist downloads + user data outside the container:
#   docker run -d -p 127.0.0.1:5000:5000 -e REMS_ACCESS_TOKEN=<32+ chars> \
#     -e REMS_ALLOWED_HOSTS=localhost,127.0.0.1 \
#     -v "$(pwd)/Rems Dl:/app/Rems Dl" -v "$(pwd)/database:/app/database" \
#     ghcr.io/remlover-dev/rem-dl:latest
# Public site: keep the loopback publish, front it with a reverse proxy that
# passes the original Host header (nginx: proxy_set_header Host $host), and
# set REMS_ALLOWED_HOSTS to the public hostname. See README "Running with
# Docker" for a full nginx example.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "Rems_Dl.py"]
