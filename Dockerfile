FROM python:3.14 AS dependencies
COPY --from=ghcr.io/astral-sh/uv:0.5.29 /uv /uvx /bin/
ENV UV_LINK_MODE=copy
ENV UV_COMPILE_BYTECODE=1
ENV UV_PYTHON_DOWNLOADS=0
ENV UV_PROJECT_ENVIRONMENT=/opt/.venv
WORKDIR /opt
COPY ./pyproject.toml ./uv.lock* ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --no-dev --no-install-project


FROM dependencies AS dev
# Install curl and ffmpeg for image/video processing
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends \
    curl ffmpeg
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync
ENV PATH="/opt/.venv/bin:$PATH"
ENV VIRTUAL_ENV="/opt/.venv"
ENV LOGURU_LEVEL="DEBUG"
CMD ["sleep", "infinity"]

FROM dependencies AS build
# This copies the package, including the migrations folder inside it
COPY ./app ./app
COPY ./alembic.ini ./alembic.ini
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --no-dev --frozen --no-editable

FROM python:3.14-slim AS production
# Bring over the entire compiled virtual env
COPY --from=build /opt/.venv /opt/.venv
# Bring over the alembic.ini from the build context
COPY --from=build /opt/alembic.ini /app/alembic.ini
# Install curl and ffmpeg for image/video processing
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends \
    curl ffmpeg

ENV PATH="/opt/.venv/bin:$PATH"
ENV VIRTUAL_ENV="/opt/.venv"
ENV LOGURU_LEVEL="INFO"
WORKDIR /app

COPY --chmod=755 ./entrypoint.sh ./
ENTRYPOINT ["./entrypoint.sh"]
CMD ["python", "-m", "app"]