FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PORT=8000
EXPOSE 8000

# IMPORTANT: Keep --workers 1 so in-memory session state is shared across all requests
CMD ["sh", "-c", "python3 -m uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --backlog 2048 --timeout-keep-alive 30"]
