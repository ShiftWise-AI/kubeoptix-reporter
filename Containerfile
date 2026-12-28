FROM registry.access.redhat.com/ubi9/python-311:latest

USER 0

WORKDIR /app

ENV LOG_DIR=/app/logs/ \
    DATA_DIR=/app/data/reports \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    KUBEOPTIX_API_HOST=0.0.0.0 \
    KUBEOPTIX_API_PORT=8000 \
    LOG_LEVEL=INFO

RUN dnf install -y \
    fontconfig \
    harfbuzz \
    liberation-mono-fonts \
    pango \
    urw-base35-nimbus-sans-fonts \
    && dnf clean all \
    && mkdir -p "$LOG_DIR" "$DATA_DIR" \
    && chgrp -R 0 /app \
    && chmod -R g=u /app

COPY pyproject.toml /app/pyproject.toml

COPY src/ /app/src/
COPY pdf_generator/ /app/pdf_generator/
COPY assets/ /app/assets/

RUN python3 -m pip install --no-cache-dir . \
    && chgrp -R 0 /app \
    && chmod -R g=u /app

USER 1001

EXPOSE 8000

ENTRYPOINT []
CMD ["python3", "-m", "uvicorn", "src.api:app", "--host", "0.0.0.0", "--port", "8000"]



