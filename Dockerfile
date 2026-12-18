FROM python:3.11-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUTF8=1 RENT_PARSER=local
WORKDIR /app
COPY requirements.txt requirements-vectors.txt ./
RUN --mount=type=cache,target=/root/.cache/pip python -m pip install --timeout 40 --retries 5 -r requirements-vectors.txt \
    && python -m pip check \
    && useradd --create-home --uid 10001 rentagent \
    && mkdir runtime && chown rentagent:rentagent runtime
COPY backend ./backend
COPY fixtures ./fixtures
USER rentagent
EXPOSE 8018
CMD ["python", "-m", "uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "8018", "--workers", "1", "--no-access-log"]
