# Airflow for the sales practice pipeline: ONE light container.
# "slim" = Airflow core + a few default providers, about 500 MB instead of 1.1 GB. Version pinned.
FROM apache/airflow:slim-3.3.2-python3.12

# LightGBM's Linux wheel needs the OpenMP runtime (libgomp1), which the slim image does not ship.
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 \
 && apt-get clean && rm -rf /var/lib/apt/lists/*
USER airflow

# The pipeline's own packages. ${HOME}/constraints.txt is the constraints file the image was built with:
# it pins every package Airflow depends on, so this install cannot upgrade one of them by accident.
COPY requirements-airflow.txt /tmp/requirements-airflow.txt
RUN pip install --no-cache-dir -r /tmp/requirements-airflow.txt \
        apache-airflow-providers-standard \
        --constraint "${HOME}/constraints.txt"
