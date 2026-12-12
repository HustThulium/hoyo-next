ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOYO_DATA=/data
WORKDIR /app
COPY requirements.txt ./
COPY wheels/ /tmp/wheels/
RUN if ls /tmp/wheels/*.whl >/dev/null 2>&1; then pip install --no-index --find-links=/tmp/wheels -r requirements.txt; else pip install --no-cache-dir -r requirements.txt; fi
COPY config config
COPY planner planner
COPY branding branding
COPY manage.py ./
RUN HOYO_SECRET_KEY=build-only python manage.py collectstatic --noinput && chown 10001 /data
USER 10001:10001
CMD ["sh", "-c", "set -e; python manage.py migrate --noinput; python manage.py autobackup & exec gunicorn --bind 0.0.0.0:8000 --workers 2 config.wsgi"]
