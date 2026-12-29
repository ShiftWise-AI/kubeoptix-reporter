FROM registry.access.redhat.com/ubi10:1785332448

USER 0

WORKDIR /app

ENV LOG_DIR=/app/logs/ \
    DATA_DIR=/app/data/reports \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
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
    python3 \
    python3-pip \
    urw-base35-nimbus-sans-fonts \
    && dnf clean all \
    && python3 -m venv "$VIRTUAL_ENV" \
    && mkdir -p "$LOG_DIR" "$DATA_DIR" \
    && chgrp -R 0 /app \
    && chmod -R g=u /app

COPY pyproject.toml /app/pyproject.toml

COPY src/ /app/src/
COPY pdf_generator/ /app/pdf_generator/
COPY assets/ /app/assets/

RUN python -m pip install --no-cache-dir . \
    && chgrp -R 0 /app \
    && chmod -R g=u /app

USER 1001

EXPOSE 8000

CMD ["python3", "-m", "uvicorn", "src.api:app", "--host", "0.0.0.0", "--port", "8000"]



