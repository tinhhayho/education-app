#!/usr/bin/env bash
# Deploy the weekly-report server on a fresh machine, in Docker, in one command.
#
#   server/deploy/deploy-docker.sh --admin boss
#
# What it does, in order — and it is safe to run again, every step over:
#
#   1. builds the image, RUNNING THE WHOLE TEST SUITE inside the build first
#      (--skip-tests skips that stage; the deploy is then only as verified as your last one)
#   2. creates the data directory on the host — the one thing that must survive the container
#   3. replaces any running container with a fresh one on the new image (the data directory
#      is a bind mount, so replacing the container loses nothing)
#   4. waits for /healthz to answer
#   5. with --admin: creates the FIRST manager account and prints its password ONCE
#
# The container runs as YOUR uid, so everything in the data directory is plainly yours on the
# host: weeks/ is readable, the git history is `git -C <dir> log`, and a backup is
#   docker exec weekly-report python -m server.cli backup
# followed by copying <data-dir>/backups/ somewhere else.
#
# Plain HTTP on a LAN, like the bare-metal install. The systemd units beside this script are the
# no-Docker alternative; use one or the other, not both on one machine (the data directory is
# flock-guarded — the second server refuses to start, by design).

set -euo pipefail

die() { printf '%s\n' "$1" >&2; exit 2; }

usage() {
    sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'
    cat <<'EOF'
Options:
  --admin NAME        create the first manager account (printed password, shown once)
  --data-dir DIR      host directory for all state   (default: /var/lib/weekly-report as root,
                                                      ~/weekly-report-data otherwise)
  --port N            host port to serve on          (default: 8383)
  --tz ZONE           IANA timezone for week boundaries (default: the host's, else UTC)
  --base-url URL      the address colleagues type    (default: http://<this host's IP>:<port>)
  --allowed-hosts L   extra Host headers for /mcp, comma-separated (proxy or DNS names)
  --image TAG         image tag                      (default: weekly-report)
  --name NAME         container name                 (default: weekly-report)
  --skip-tests        do not run the test suite during the build
  -h, --help          this text
EOF
    exit 0
}

# --- what was asked for ---------------------------------------------------------------------------

DATA_DIR=""
PORT=8383
TZ_NAME=""
BASE_URL=""
ALLOWED_HOSTS=""
ADMIN=""
IMAGE=weekly-report
NAME=weekly-report
RUN_TESTS=1

while [ $# -gt 0 ]; do
    case "$1" in
        --admin)         ADMIN="${2:?--admin needs a name}"; shift 2 ;;
        --data-dir)      DATA_DIR="${2:?--data-dir needs a directory}"; shift 2 ;;
        --port)          PORT="${2:?--port needs a number}"; shift 2 ;;
        --tz)            TZ_NAME="${2:?--tz needs an IANA name}"; shift 2 ;;
        --base-url)      BASE_URL="${2:?--base-url needs a URL}"; shift 2 ;;
        --allowed-hosts) ALLOWED_HOSTS="${2:?--allowed-hosts needs a list}"; shift 2 ;;
        --image)         IMAGE="${2:?--image needs a tag}"; shift 2 ;;
        --name)          NAME="${2:?--name needs a name}"; shift 2 ;;
        --skip-tests)    RUN_TESTS=0; shift ;;
        -h|--help)       usage ;;
        *)               die "unknown option $1 — try --help" ;;
    esac
done

case "$PORT" in *[!0-9]*|'') die "--port must be a number, got \"$PORT\"" ;; esac

# --- where everything is --------------------------------------------------------------------------

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
[ -f "$REPO/week.py" ] && [ -f "$REPO/Dockerfile" ] && [ -d "$REPO/server" ] \
    || die "this script lives in server/deploy/ of the weekly-report checkout; $REPO is not it"

command -v docker >/dev/null 2>&1 || die "docker is not installed — install it, or use the systemd units beside this script"
docker info >/dev/null 2>&1 || die "docker is installed but the daemon is not reachable (permissions? try the docker group, or sudo)"

if [ -z "$DATA_DIR" ]; then
    if [ "$(id -u)" -eq 0 ]; then DATA_DIR=/var/lib/weekly-report; else DATA_DIR="$HOME/weekly-report-data"; fi
fi

if [ -z "$TZ_NAME" ]; then
    if [ -r /etc/timezone ]; then TZ_NAME="$(cat /etc/timezone)"
    elif [ -L /etc/localtime ]; then TZ_NAME="$(readlink /etc/localtime | sed 's|.*/zoneinfo/||')"
    else TZ_NAME=UTC; echo "note: could not read the host timezone; using UTC. Week boundaries follow it — pass --tz if the team works elsewhere."
    fi
fi

if [ -z "$BASE_URL" ]; then
    HOST_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
    [ -n "$HOST_IP" ] || HOST_IP=127.0.0.1
    BASE_URL="http://$HOST_IP:$PORT"
fi

# --- build, tests first ---------------------------------------------------------------------------

cat <<'BANNER'
weekly-report deploy — installing IN DOCKER (an image built here, a container, and your data
directory bind-mounted into it). Nothing is installed onto this machine outside Docker.

  To install directly on this machine instead, stop here and run:  server/deploy/setup.sh

Use one or the other, not both: the data directory is flock-guarded, so whichever server starts
second refuses to start.
BANNER

# The whole build output goes to a file, always. Docker's default progress display collapses what
# it has already shown, so a suite that fails inside a build leaves nothing on screen to read —
# and "the test suite failed" with no way to find out which test is a dead end for whoever ran
# this. `--progress=plain` keeps every line, and the file is named in the failure.
BUILD_LOG="${TMPDIR:-/tmp}/weekly-report-build.log"

if [ "$RUN_TESTS" -eq 1 ]; then
    echo "building with the test suite (once per code change; --skip-tests to skip) ..."
    echo "  full output: $BUILD_LOG"
    if ! docker build --progress=plain --target test -t "$IMAGE-test" "$REPO" >"$BUILD_LOG" 2>&1; then
        echo >&2
        echo "--- the last 40 lines of $BUILD_LOG ---" >&2
        tail -40 "$BUILD_LOG" >&2
        echo >&2
        echo "The first failure is usually the only one that matters — hundreds of errors after it" >&2
        echo "are the same cause repeating. Find it with:" >&2
        echo "    grep -A 30 'ERRORS\|ERROR at setup\|FAILURES' $BUILD_LOG | head -50" >&2
        echo >&2
        echo "If they are timeouts rather than assertions, the cause is the machine and not the" >&2
        echo "code: security software that inspects every exec (an EDR agent) can make the several" >&2
        echo "thousand subprocesses this suite runs take minutes instead of seconds. Ask for" >&2
        echo "/var/lib/docker to be excluded from scanning, or build this image somewhere else and" >&2
        echo "pull it here." >&2
        die "the test suite failed inside the build — that image does not deploy"
    fi
    echo "  suite passed: $(grep -oE '[0-9]+ passed[^)]*' "$BUILD_LOG" | tail -1)"
fi
echo "building the runtime image ..."
docker build --progress=plain -t "$IMAGE" "$REPO" >>"$BUILD_LOG" 2>&1 || {
    tail -30 "$BUILD_LOG" >&2
    die "docker build failed — the full output is in $BUILD_LOG"
}

# --- the data directory ---------------------------------------------------------------------------

mkdir -p "$DATA_DIR" || die "cannot create $DATA_DIR"
DATA_DIR="$(cd "$DATA_DIR" && pwd)"
[ -w "$DATA_DIR" ] || die "$DATA_DIR is not writable by $(id -un) — the container runs as this user"

# --- replace the container ------------------------------------------------------------------------

if docker container inspect "$NAME" >/dev/null 2>&1; then
    echo "replacing the running container (the data directory is on the host; nothing is lost) ..."
    docker rm -f "$NAME" >/dev/null
fi

RUN_ARGS=(
    -d --name "$NAME" --restart unless-stopped
    --user "$(id -u):$(id -g)"
    -p "$PORT:8383"
    -v "$DATA_DIR:/data"
    -e WEEKLY_TIMEZONE="$TZ_NAME"
    -e WEEKLY_BASE_URL="$BASE_URL"
)
[ -n "$ALLOWED_HOSTS" ] && RUN_ARGS+=(-e WEEKLY_ALLOWED_HOSTS="$ALLOWED_HOSTS")

docker run "${RUN_ARGS[@]}" "$IMAGE" >/dev/null || die "docker run failed"

# --- wait for it to answer ------------------------------------------------------------------------

echo -n "waiting for /healthz "
for _ in $(seq 1 30); do
    if docker exec "$NAME" python -c \
        "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8383/healthz', timeout=3).status==200 else 1)" \
        >/dev/null 2>&1; then
        echo "— up."; UP=1; break
    fi
    if ! docker container inspect --format '{{.State.Running}}' "$NAME" 2>/dev/null | grep -q true; then
        echo; docker logs --tail 20 "$NAME" >&2 || true
        die "the container stopped during startup — its last lines are above (a bad timezone or an unwritable data directory stop it on purpose)"
    fi
    echo -n "."; sleep 1
done
[ "${UP:-0}" -eq 1 ] || { docker logs --tail 20 "$NAME" >&2 || true; die "no answer from /healthz after 30s — the container's last lines are above"; }

# --- the first account ----------------------------------------------------------------------------

if [ -n "$ADMIN" ]; then
    PASSWORD="$(docker exec "$NAME" python -c 'import secrets; print(secrets.token_urlsafe(12))')"
    set +e
    # Down a pipe, never as an argument. An argument is public while the process runs: every
    # account on this host can read /proc/<pid>/cmdline, `ps` prints it, the shell writes it to a
    # history file, and `docker inspect` keeps it for the life of the container. This script used
    # to pass --password and that is how the password of the very first manager leaked.
    INIT_OUT="$(printf '%s\n' "$PASSWORD" \
        | docker exec -i "$NAME" python -m server.cli init-admin "$ADMIN" --password-stdin 2>&1)"
    INIT_RC=$?
    set -e
    if [ $INIT_RC -eq 0 ]; then
        echo
        echo "first manager created — COPY THIS NOW, it is shown once and stored nowhere:"
        echo "    username: $ADMIN"
        echo "    password: $PASSWORD"
    elif printf '%s' "$INIT_OUT" | grep -q "already has accounts"; then
        echo "accounts already exist — init-admin skipped ($ADMIN was not created, nothing was changed)."
    else
        die "init-admin failed: $INIT_OUT"
    fi
fi

# --- what you have now ----------------------------------------------------------------------------

cat <<EOF

deployed.
    sign in     $BASE_URL/login
    health      $BASE_URL/healthz
    data        $DATA_DIR            (weeks/, week.py, db/, and the git history — back THIS up)
    logs        docker logs -f $NAME
    backup      docker exec $NAME python -m server.cli backup     then copy $DATA_DIR/backups/
    add people  docker exec -it $NAME python -m server.cli add-user <name>
    update      git pull, then run this script again — tests run, container replaced, data stays
EOF
if [ -z "$ADMIN" ]; then
    echo "no accounts were touched. On a fresh instance make the first manager with:"
    echo "    docker exec -it $NAME python -m server.cli init-admin <name>"
fi
