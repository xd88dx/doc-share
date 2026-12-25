# doc-share: single-file Python service, standard library only.
FROM python:3.12-alpine

WORKDIR /app
COPY app.py ./

# Run as a non-root user; all state lives in the /data volume.
RUN adduser -D -H docshare \
    && mkdir -p /data \
    && chown docshare:docshare /data
USER docshare

ENV DOCSHARE_PORT=26519 \
    DOCSHARE_DATA=/data \
    PYTHONUNBUFFERED=1
# DOCSHARE_KEY must be supplied at runtime, e.g. -e DOCSHARE_KEY=...

EXPOSE 26519
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD wget -qO- http://127.0.0.1:26519/healthz | grep -qx ok

CMD ["python3", "app.py"]
