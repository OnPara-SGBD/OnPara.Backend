FROM python:3.12-slim

WORKDIR /code

# Tesseract amb català i castellà, per escanejar bitllets (bloc 2, RF-08)
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-cat tesseract-ocr-spa \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

COPY . .

EXPOSE 8000

# --reload: en desenvolupament l'API es reinicia sola quan canvies un fitxer
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]
