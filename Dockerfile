FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.13 /uv /uvx /bin/

WORKDIR /app
COPY --from=sdk . /agentic-sdk
COPY . /app
RUN uv sync --no-dev --frozen

ENV PATH="/app/.venv/bin:${PATH}"
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV HOME=/tmp
USER 1000:1000
EXPOSE 8080

CMD ["uvicorn", "agentic_job_scout.service:app", "--host", "0.0.0.0", "--port", "8080"]
