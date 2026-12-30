FROM python:3.15-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY wp360_mcp ./wp360_mcp

RUN useradd --system --no-create-home app
USER app

EXPOSE 8000
CMD ["python", "-m", "wp360_mcp"]
