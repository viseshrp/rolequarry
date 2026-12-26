FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
WORKDIR /app

FROM base AS hub
RUN pip install --no-cache-dir datasette==0.65.7 uvicorn==0.58.0 tzdata
COPY app /app
USER 1000:1000
CMD ["python","hub.py"]

FROM base AS renderer
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && pip install --no-cache-dir playwright==1.66.1 \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*
COPY app/render_server.py /app/
USER 1000:1000
CMD ["python","render_server.py"]

FROM base AS worker
RUN pip install --no-cache-dir Scrapy==2.20.0 ats-scrapers==0.4.0 tzdata
RUN pip install --no-cache-dir --only-binary=:all: duckdb==2.0.1
RUN pip install --no-cache-dir --only-binary=:all: reportlab==5.2.0 pypdf==7.4.2
COPY app /app
USER 1000:1000
CMD ["python","schedule.py"]

FROM base AS research
RUN pip install --no-cache-dir --only-binary=:all: duckdb==2.0.1 reportlab==5.2.0 pypdf==7.4.2 tzdata
COPY app /app
USER 1000:1000
ENV TZ=America/New_York
ENTRYPOINT ["python","-B","research.py"]
CMD ["--help"]

FROM hub AS lake
USER root
RUN pip install --no-cache-dir --only-binary=:all: duckdb==2.0.1 nh3==0.3.8 tzdata
USER 1000:1000
CMD ["python","lake_web.py"]
