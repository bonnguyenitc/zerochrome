# syntax=docker/dockerfile:1
# @remotion-rattle/cloudrun renderer service image.
#
# Build context is the repository ROOT (build/remotion-rattle + cloud/ are copied):
#   docker build -f cloud/cloudrun/Dockerfile -t remotion-rattle-cloudrun .
#
# Base is Debian bookworm slim (ffmpeg + Node.js from apt, ca-certificates),
# running as non-root UID/GID 10001. The native Rattle binary is a static PIE
# ELF (no PT_INTERP, zero shared-library dependencies - verified with readelf/ldd)
# so it executes on any Linux x86-64 kernel without extra runtime libraries.
# ffmpeg from Debian bookworm provides libx264 + AAC for chunk encoding/muxing.
#
# Optional NVIDIA L4 GPU on Cloud Run: Cloud Run injects the driver; the service
# sets NVIDIA_DRIVER_CAPABILITIES=compute,utility in the deployed container env
# when gpu.enabled is true (see src/config.js buildServiceRequest).
FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    NODE_ENV=production \
    PORT=8080 \
    HOST=0.0.0.0 \
    REMOTION_RATTLE_BIN=/app/bin/remotion-rattle \
    REMOTION_WORK_ROOT=/tmp/rattle-work

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        nodejs \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Native Rattle renderer ELF (x86-64, static PIE) + Node/JS service code.
COPY build/remotion-rattle /app/bin/remotion-rattle
COPY cloud/shared /app/cloud/shared
COPY cloud/cloudrun/service-server.mjs /app/cloud/cloudrun/service-server.mjs
COPY cloud/cloudrun/src /app/cloud/cloudrun/src
COPY cloud/cloudrun/package.json /app/cloud/cloudrun/package.json

RUN chmod 0755 /app/bin/remotion-rattle \
    && mkdir -p /tmp/rattle-work \
    && chown -R 10001:10001 /app /tmp/rattle-work

# Non-root runtime user (numeric UID so no /etc/passwd entry is required).
USER 10001

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD node -e "require('http').get('http://127.0.0.1:'+(process.env.PORT||8080)+'/healthz',function(r){process.exit(r.statusCode===200?0:1)}).on('error',function(){process.exit(1)})"

CMD ["node", "/app/cloud/cloudrun/service-server.mjs"]
