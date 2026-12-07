FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv
RUN uv pip install --system --no-cache \
    "datasette>=0.65,<1.0" \
    datasette-search-all \
    datasette-render-markdown \
    "huggingface_hub>=0.23"

WORKDIR /app
COPY metadata.yml fetch.py start.sh /app/
COPY templates /app/templates
# Staged by deploy.sh: update_search_db.py and the modules it imports.
COPY build_scripts /app/scripts
RUN chmod +x /app/start.sh

ENV DATA_DIR=/data PORT=8080
EXPOSE 8080
CMD ["/app/start.sh"]
