ARG PYTHON_IMAGE=python:3.11-bookworm
FROM ghcr.io/astral-sh/uv:0.7.13 AS uv
FROM ${PYTHON_IMAGE}
ARG SDK_UID=1000
ARG SDK_GID=1000
COPY --from=uv /uv /usr/local/bin/uv
RUN groupadd --non-unique --gid ${SDK_GID} demo \
    && useradd --non-unique --uid ${SDK_UID} --gid ${SDK_GID} --create-home --home-dir /demo demo
ENV HOME=/demo XDG_CONFIG_HOME=/demo/.config SHELL=/bin/bash \
    FESTIVAL_HOME=/demo/.obey/installer UV_CACHE_DIR=/demo/.cache/uv UV_PYTHON_DOWNLOADS=never \
    PATH=/demo/.obey/installer/bin:/demo/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
USER demo
WORKDIR /sdk
