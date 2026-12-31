FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates libcairo2 libatomic1 fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Headless Chromium for screenshots of UI mockups (HTML -> PNG), shared by every user of the image
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN playwright install --with-deps --only-shell chromium && rm -rf /var/lib/apt/lists/* && chmod -R a+rX /ms-playwright
# Unprivileged runtime user. /workspace is created here so a new named volume
# inherits this ownership.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /home/app --create-home app \
    && mkdir -p /workspace && chown app:app /workspace
COPY alembic.ini .
COPY alembic ./alembic
COPY app ./app
COPY tests ./tests
USER app
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
