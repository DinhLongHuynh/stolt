FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8080 \
    CATALOG_ROOT=/srv/stolt \
    REPO_URL=https://github.com/DinhLongHuynh/stolt \
    REPO_BRANCH=main

WORKDIR /srv/stolt
COPY app/ app/
COPY skills/ skills/
COPY MCP/ MCP/
COPY agents/__init__.py agents/
COPY agents/explorer/ agents/explorer/

RUN useradd --system --no-create-home catalog
USER catalog

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz')"
CMD ["python", "app/server.py"]
