# Airflow for the sales practice pipeline: ONE container. Version pinned: 3.3.2, Python 3.12.
# Base image is a build argument:
#   - laptop (default): the "slim" image, Airflow core + a few default providers, ~0.5 GB instead of 1.1 GB;
#   - server: the full apache/airflow:3.3.2-python3.12, because it is already there (nothing to download).
ARG AIRFLOW_IMAGE=apache/airflow:slim-3.3.2-python3.12
FROM ${AIRFLOW_IMAGE}

# LightGBM's Linux wheel needs the OpenMP runtime (libgomp1). Install it only if the base image lacks it.
# ForceIPv4: some networks resolve IPv6 addresses but cannot route them.
USER root
RUN if ! ldconfig -p | grep -q libgomp.so.1; then \
        apt-get -o Acquire::ForceIPv4=true update \
     && apt-get -o Acquire::ForceIPv4=true install -y --no-install-recommends libgomp1 \
     && apt-get clean && rm -rf /var/lib/apt/lists/*; \
    fi
USER airflow

# The pipeline's own packages. ${HOME}/constraints.txt is the constraints file the image was built with:
# it pins every package Airflow depends on, so this install cannot upgrade one of them by accident.
COPY requirements-airflow.txt /tmp/requirements-airflow.txt
RUN pip install --no-cache-dir -r /tmp/requirements-airflow.txt \
        apache-airflow-providers-standard \
        --constraint "${HOME}/constraints.txt"
