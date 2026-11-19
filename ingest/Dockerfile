FROM python:3.12-slim

WORKDIR /code

COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

COPY . .

# -u: que els print surtin al moment a "docker compose logs ingest"
CMD ["python", "-u", "collector.py"]
