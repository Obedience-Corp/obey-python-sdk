FROM python:3.11-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.7.13 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock /deps/
RUN cd /deps \
 && UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --locked --only-group dev --only-group build --no-install-project \
    --python /usr/local/bin/python3 --no-python-downloads \
 && rm -rf /root/.cache /deps
ENV PATH=/opt/venv/bin:$PATH
