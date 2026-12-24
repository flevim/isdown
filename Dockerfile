FROM python:3.15-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements-dev.txt
COPY pulso ./pulso
COPY catalog ./catalog
COPY tests ./tests
RUN useradd --system --uid 10001 --no-create-home pulso && chown -R pulso /app
USER pulso
CMD ["uvicorn", "pulso.web.app:app", "--host", "0.0.0.0", "--port", "8090", "--proxy-headers", "--forwarded-allow-ips", "*"]
