FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    HEALTHCHECK_FILE=/tmp/ravebot-heartbeat

# Non-root user with a fixed UID/GID matching the Azure Files mountOptions (uid=10001,gid=10001)
RUN groupadd --gid 10001 appuser \
 && useradd --uid 10001 --gid 10001 --no-log-init --create-home --home-dir /home/appuser appuser

WORKDIR /home/appuser/app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py models.py settings.py persistence.py onboarding.py handler_utils.py healthcheck.py events_calendar.py ra.py dice.py text.py utils.py graphql_query_template.json ./

ARG APP_VERSION=dev
ENV APP_VERSION=${APP_VERSION}

# The Azure Files mount (uid=10001, dir_mode=0700) covers /home/appuser/data. The
# image directory under it is root-owned and read-only, so if the share is missing
# or drops, appuser can't write state into the container's own filesystem.
RUN mkdir -p /home/appuser/data \
 && chown -R appuser:appuser /home/appuser/app \
 && chown root:root /home/appuser/data \
 && chmod 0555 /home/appuser/data

USER appuser

# Liveness heartbeat written by the bot. Azure Container Apps does not run Docker
# HEALTHCHECKs; this is for docker run / compose and local diagnostics.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD ["python", "healthcheck.py"]

CMD ["python", "main.py"]
