# Airflow, plus the platform's own runtime dependencies in a separate virtualenv (/opt/hdp-venv),
# so the pipeline's locked versions never clash with Airflow's. Tasks run the platform's code
# with that interpreter; the code is mounted read-only at /opt/hdp (docker-compose.yml), so a
# code change needs no rebuild. requirements.txt is exported from uv.lock with hashes
# (`make airflow-requirements`; `make lint` checks it is in sync).
FROM apache/airflow:3.4.0-python3.12

USER root
COPY requirements.txt /tmp/hdp-requirements.txt
RUN python -m venv /opt/hdp-venv \
    && /opt/hdp-venv/bin/pip install --no-cache-dir --no-deps --require-hashes \
        -r /tmp/hdp-requirements.txt \
    && rm /tmp/hdp-requirements.txt
USER airflow
