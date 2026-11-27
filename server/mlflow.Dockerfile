# MLflow tracking server (full package: server + UI). Same version as the client in the Airflow image.
FROM python:3.12-slim
RUN pip install --no-cache-dir mlflow==3.18.0
