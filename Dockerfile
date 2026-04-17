FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    antiword \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p /app/data/email_templates /app/data/resumes /app/data/generated/reports /app/data/generated/offers /app/data/generated/emails /app/data/logs /app/data/oauth

EXPOSE 8000

CMD ["python", "main.py", "--transport", "stdio"]

