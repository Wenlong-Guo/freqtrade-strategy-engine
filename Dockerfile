ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}

ENV PYTHONPATH=/app/src \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY src/fse /app/src/fse
RUN groupadd --system --gid 10001 fse \
    && useradd --system --uid 10001 --gid fse --home-dir /nonexistent --shell /usr/sbin/nologin fse
USER 10001:10001
EXPOSE 8787
ENTRYPOINT ["python", "-m", "fse.cli"]
CMD ["web", "serve", "--directory", "/data", "--host", "0.0.0.0", "--port", "8787", "--username", "viewer", "--password-file", "/run/secrets/fse-web-password", "--certfile", "/run/secrets/fse-web-cert", "--keyfile", "/run/secrets/fse-web-key"]
