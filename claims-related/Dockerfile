FROM python:3.13-alpine AS builder
ENV LC_ALL='en_US.UTF-8'

RUN apk update \
    && apk upgrade --no-cache

WORKDIR /home/app/

COPY uv.lock pyproject.toml .python-version ./
RUN pip install uv
RUN uv sync --extra dev --no-cache

FROM python:3.13-alpine AS runtime

RUN apk update \
    && apk upgrade --no-cache

WORKDIR /home/app/

COPY --from=builder /home/app/.venv/ /home/app/.venv/
COPY single_source/ /home/app/single_source/
COPY tests /home/app/tests/

# Hardening: Create non-root user
RUN addgroup -S appgroup \
&& adduser -S appuser -G appgroup \
&& chown -R appuser:appgroup /home/app/

USER appuser

ENV PATH="/home/app/.venv/bin:$PATH"
ENV PYTHONPATH="/home/app/"
