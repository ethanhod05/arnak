FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir -e .

COPY . .

EXPOSE 8402
CMD ["uvicorn", "arnak.proxy:app", "--host", "0.0.0.0", "--port", "8402"]
