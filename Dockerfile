FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt ./requirements.txt
# Сеть до PyPI бывает медленной/фильтрованной: индекс и таймаут вынесены
# в build args (PIP_INDEX_URL, PIP_TIMEOUT) — см. docker-compose.yml и README.
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_TIMEOUT=60
RUN pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" --timeout "${PIP_TIMEOUT}" --retries 10 -r requirements.txt
COPY . .
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /app/staticfiles \
    && chown -R appuser:appuser /app
USER appuser
EXPOSE 8000
CMD ["gunicorn", "learning_project.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "60"]
