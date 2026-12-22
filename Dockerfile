# syntax=docker/dockerfile:1

# ---- web interface
FROM --platform=$BUILDPLATFORM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- Chromium: exactly the build that this version of Playwright was tested with
FROM mcr.microsoft.com/playwright/python:v1.66.1-noble AS browser

# ---- application
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      python3 python3-venv ca-certificates tini tzdata \
      ffmpeg adb \
      tigervnc-standalone-server openbox xauth x11-xkb-utils xkb-data \
      fonts-liberation fonts-noto-core fonts-noto-cjk fonts-noto-color-emoji \
      libatomic1 libasound2t64 libatk-bridge2.0-0t64 libatk1.0-0t64 libatspi2.0-0t64 libcairo2 libcups2t64 libdbus-1-3 libdrm2 \
      libgbm1 libglib2.0-0t64 libnspr4 libnss3 libpango-1.0-0 libx11-6 libxcb1 libxcomposite1 libxdamage1 libxext6 \
      libxfixes3 libxkbcommon0 libxrandr2 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=browser /ms-playwright/chromium-*/ /opt/chromium/
RUN ln -s "$(find /opt/chromium -maxdepth 2 -name chrome -type f)" /usr/local/bin/castwerk-chromium

COPY server/requirements.txt /app/server/
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r /app/server/requirements.txt
COPY server/ /app/server/
RUN /opt/venv/bin/pip install --no-cache-dir --no-deps /app/server && rm -rf /app/server/build
COPY --from=web /web/dist /app/web
COPY LICENSE THIRD_PARTY.md /app/

# The image already has a user "ubuntu" with this number, which only wastes a name.
RUN userdel -r ubuntu 2>/dev/null; useradd --uid 1000 --home-dir /data --shell /usr/sbin/nologin castwerk \
 && install -d -o castwerk -g castwerk -m 700 /data
USER castwerk
WORKDIR /data
VOLUME /data

ENV HOME=/data CASTWERK_DATA=/data CASTWERK_WEB=/app/web CASTWERK_CHROMIUM=/usr/local/bin/castwerk-chromium CASTWERK_HOST=0.0.0.0
EXPOSE 8420
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD ["/opt/venv/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8420/api/health', timeout=4)"]
ENTRYPOINT ["tini", "-g", "--", "/opt/venv/bin/castwerk"]
