# Base image and every dependency pinned by hash (requirements.txt from `pip-compile --generate-hashes requirements.in`).
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt
# Code is root-owned and read-only to the bot. Run with `--user <UID>`, the owner of the secrets file; /data (a named
# volume: strikes, FAQ, counters) is owned by that UID, so a new volume starts out writable for it.
ARG UID=65534
WORKDIR /app
COPY mtbot ./mtbot
COPY tests ./tests
COPY scripts ./scripts
COPY RULES.md .
RUN mkdir /data && chown ${UID} /data
USER ${UID}
RUN python -m unittest discover -s tests -t . -q
# discord.py closes the gateway and HTTP session cleanly on SIGINT (KeyboardInterrupt); `docker stop` sends this.
STOPSIGNAL SIGINT
CMD ["python", "-u", "-m", "mtbot"]
