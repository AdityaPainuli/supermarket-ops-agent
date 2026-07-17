FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir \
    claude-agent-sdk \
    python-telegram-bot \
    reportlab \
    python-pptx \
    matplotlib

COPY src/ src/

# /data is the Railway volume: SQLite DB, session transcripts, artifacts
ENV DB_PATH=/data/store.db \
    ARTIFACTS_DIR=/data/artifacts \
    CLAUDE_CONFIG_DIR=/data/.claude \
    MPLCONFIGDIR=/tmp/mpl

# Runs as root: Railway volumes mount root-owned, and a non-root user cannot
# open SQLite on /data. Acceptable for a single-service demo container.
CMD ["python", "-m", "src.main"]
