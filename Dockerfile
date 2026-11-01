FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY pyproject.toml ./
COPY preflight ./preflight
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir .
COPY alembic.ini ./
COPY migrations ./migrations

RUN useradd --create-home --uid 10001 preflight
USER preflight

CMD ["uvicorn", "preflight.api:app", "--host", "0.0.0.0", "--port", "8000"]
