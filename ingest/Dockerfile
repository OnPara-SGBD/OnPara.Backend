FROM python:3.12-slim

WORKDIR /code

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# -u: que els print surtin al moment a "docker compose logs ingest"
CMD ["python", "-u", "collector.py"]
