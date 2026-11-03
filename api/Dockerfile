FROM python:3.12-slim

WORKDIR /code

COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

COPY . .

EXPOSE 8000

# --reload: en desenvolupament l'API es reinicia sola quan canvies un fitxer
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]
