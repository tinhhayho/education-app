# The weekly-report server as an image. Three stages:
#
#   base     python 3.14 + git + the pinned requirements + the code
#   test     the whole pytest suite, run DURING the build — `docker build --target test .`
#            fails the build if one test fails, which is what "verify by running" means here
#   runtime  what actually ships: base, a non-root user, a healthcheck
#
# The layout inside the image mirrors the checkout on purpose: /app/week.py beside /app/server/,
# because server/weekfs.py resolves the week.py it syncs into the data directory as the one
# INSTALLED NEXT TO IT (repo_weekpy: parent.parent / "week.py"). Move either and the server
# refuses to start rather than serving records read with a tool it cannot checksum.
#
# The data directory is everything and it is NOT in the image. Mount it at /data — it holds
# weeks/, the synced copy of week.py, the SQLite database and the git history that is the audit
# trail. Back that directory up; the container is disposable.
#
# Plain HTTP, LAN only, exactly like the bare-metal install — the container binds 0.0.0.0 and the
# host's port mapping is the boundary. TLS, if ever needed, is a reverse proxy's job in front.

FROM python:3.14-slim AS base

# git: every accepted write is a commit (server/gitstore.py shells out to it).
# tzdata: WEEKLY_TIMEZONE is an IANA name and the server refuses to start on one it cannot load.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY server/requirements.txt server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt

COPY week.py ./
COPY server/ server/


FROM base AS test

# Debian's python3 puts an interpreter at /usr/bin/python3 that is NOT the server's: the stdio
# bridge is stdlib-only by contract and its tests run it on exactly that interpreter to prove it.
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir -r server/requirements-dev.txt

# The repo's four example weeks are the suite's fixtures. They exist in THIS stage only — the
# runtime stage copies week.py and server/ and nothing else, so no week file ships in the image
# that deploys.
COPY weeks/ weeks/

# As a user, not as root: the suite proves refusals (an unwritable data directory must stop the
# server), and root is the one caller Linux never refuses.
RUN useradd --create-home tester
USER tester
RUN python -m pytest server/tests -q


FROM base AS runtime

# A non-root default for anybody running the image by hand. deploy-docker.sh overrides this with
# --user so the mounted data directory is owned by whoever operates the host, not by uid 10001.
RUN useradd --system --uid 10001 --user-group --home-dir /tmp weekly
USER weekly

# git reads config from $HOME when there is one; a bind-mounted --user uid has none. /tmp always
# exists and the identity that matters is repo-local anyway (gitstore writes it into the data
# directory's .git/config itself).
ENV HOME=/tmp \
    WEEKLY_DATA_DIR=/data \
    WEEKLY_BIND=0.0.0.0

EXPOSE 8383

# The server's own /healthz: db, flock, git head, week.py checksum. urllib because the slim image
# carries no curl and the check should need nothing the server itself does not.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8383/healthz', timeout=4).status == 200 else 1)"]

CMD ["python", "-m", "server"]
