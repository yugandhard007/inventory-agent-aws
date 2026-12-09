FROM python:3.11-slim

WORKDIR /app
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ ./backend/
COPY db/schema.sql ./db/schema.sql
# Seed CSVs live outside the volume mount so the mount never hides them
COPY data/skus.csv data/stock_snapshot.csv data/demand_history.csv ./seed/

WORKDIR /app/backend
# The SQLite file lives on a persistent volume mounted at /app/data (EFS on AWS)
ENV DB_PATH=/app/data/inventory.db \
    SEED_DIR=/app/seed \
    PORT=8000
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,os; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT','8000') + '/health', timeout=4)" || exit 1

# One worker: SQLite on a network file system should have a single writer
CMD ["sh", "-c", "python init_db.py && uvicorn api:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
