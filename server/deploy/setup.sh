#!/usr/bin/env bash
# First run, on a machine that has just cloned this repository.
#
#   server/deploy/setup.sh
#
# It asks for what it cannot know, does everything it can, and leaves you with a server you can
# start and a manager account you can sign in as. Safe to run again: it never overwrites a config
# file without asking, never touches the data directory's records, and does nothing at all to an
# instance that already has accounts.
#
# What it does, in order:
#
#   1. builds the virtual environment and installs the pinned requirements
#   2. writes a config file — bind address, port, data directory, timezone, the address colleagues
#      will type
#   3. optionally sets up BACKUPS to a git repository of your own: makes a deploy key, tests the
#      remote, and writes it into the config so the button on the dashboard and the nightly timer
#      both push to it
#   4. creates the FIRST manager account and prints its password once. That account makes all the
#      others, in the browser.
#
# For Docker instead, use deploy-docker.sh beside this file. Use one or the other, not both on one
# machine — the data directory is flock-guarded and the second server refuses to start.

set -euo pipefail

die() { printf '%s\n' "$1" >&2; exit 2; }
say() { printf '\n== %s\n' "$1"; }
ask() {
    # ask <prompt> <default> ; echoes the answer. Falls back to the default with no terminal.
    local prompt="$1" fallback="${2:-}" reply=""
    if [ -t 0 ]; then
        read -r -p "$prompt${fallback:+ [$fallback]}: " reply || true
    fi
    printf '%s' "${reply:-$fallback}"
}
yes_no() {
    # yes_no <prompt> <default y|n>
    local reply
    reply="$(ask "$1 (y/n)" "$2")"
    case "$reply" in [Yy]*) return 0 ;; *) return 1 ;; esac
}

usage() {
    sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'
    cat <<'EOF'
Options (anything not given is asked for, or defaulted):
  --admin NAME         username for the first manager account
  --data-dir DIR       where all state lives      (default: /var/lib/weekly-report as root,
                                                   else ~/weekly-report-data)
  --config PATH        config file to write       (default: /etc/weekly-report.toml as root,
                                                   else <data-dir>/weekly-report.toml)
  --bind ADDR          listen address             (default: 0.0.0.0, i.e. the LAN)
  --port N             listen port                (default: 8383)
  --tz ZONE            IANA timezone for week boundaries (default: this machine's)
  --base-url URL       the address colleagues type (default: http://<this host's IP>:<port>)
  --backup-remote URL  git remote for backups; use "none" to skip being asked
  --ssh-key PATH       an existing private key to push with, instead of generating one here
  --no-input           never prompt; use flags and defaults only
  -h, --help           this text
EOF
    exit 0
}

# --- what was asked for -----------------------------------------------------------------------

ADMIN="" DATA_DIR="" CONFIG="" BIND="0.0.0.0" PORT=8383 TZ_NAME="" BASE_URL="" BACKUP_REMOTE=""
SSH_KEY=""
INTERACTIVE=1

while [ $# -gt 0 ]; do
    case "$1" in
        --admin)         ADMIN="${2:?--admin needs a name}"; shift 2 ;;
        --data-dir)      DATA_DIR="${2:?--data-dir needs a directory}"; shift 2 ;;
        --config)        CONFIG="${2:?--config needs a path}"; shift 2 ;;
        --bind)          BIND="${2:?--bind needs an address}"; shift 2 ;;
        --port)          PORT="${2:?--port needs a number}"; shift 2 ;;
        --tz)            TZ_NAME="${2:?--tz needs an IANA name}"; shift 2 ;;
        --base-url)      BASE_URL="${2:?--base-url needs a URL}"; shift 2 ;;
        --backup-remote) BACKUP_REMOTE="${2:?--backup-remote needs a URL or 'none'}"; shift 2 ;;
        --ssh-key)       SSH_KEY="${2:?--ssh-key needs a path}"; shift 2 ;;
        --no-input)      INTERACTIVE=0; shift ;;
        -h|--help)       usage ;;
        *)               die "unknown option $1 — try --help" ;;
    esac
done
[ "$INTERACTIVE" -eq 1 ] && [ -t 0 ] || INTERACTIVE=0

case "$PORT" in *[!0-9]*|'') die "--port must be a number, got \"$PORT\"" ;; esac

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
[ -f "$REPO/week.py" ] && [ -d "$REPO/server" ] \
    || die "this script lives in server/deploy/ of the weekly-report checkout; $REPO is not it"
cd "$REPO"

command -v git >/dev/null 2>&1 \
    || die "git is not installed. The data directory's history is this system's audit trail, so the server does not run without it."

# Said out loud, at the top, because the two scripts in this directory install the same server two
# completely different ways and the output of this one never mentions the other. Somebody who ran
# this expecting an image to be built watches it make a virtualenv and has no idea why.
cat <<'BANNER'
weekly-report setup — installing DIRECTLY ON THIS MACHINE (a Python virtualenv, a config file,
and the first manager account). No Docker is involved and nothing is built into an image.

  For Docker instead, stop here and run:  server/deploy/deploy-docker.sh --admin <name>

Use one or the other, not both on one machine: the data directory is flock-guarded, so whichever
server starts second refuses to start.
BANNER

# --- 1. the virtual environment ------------------------------------------------------------------

VENV="$REPO/server/.venv"
say "Python environment"
if [ -x "$VENV/bin/python" ]; then
    echo "already at server/.venv — reusing it"
else
    if command -v uv >/dev/null 2>&1; then
        uv venv --seed "$VENV" || die "uv could not create $VENV"
    else
        python3 -m venv "$VENV" 2>/dev/null \
            || die "no uv, and python3 -m venv failed. Install uv (https://docs.astral.sh/uv/) or the python3-venv package, then run this again."
    fi
fi
PY="$VENV/bin/python"
if command -v uv >/dev/null 2>&1; then
    uv pip install --quiet --python "$PY" -r server/requirements.txt
else
    "$PY" -m pip install --quiet -r server/requirements.txt
fi
echo "requirements installed"

# --- 2. the config ---------------------------------------------------------------------------------

say "Where everything lives"
if [ -z "$DATA_DIR" ]; then
    if [ "$(id -u)" -eq 0 ]; then DATA_DIR=/var/lib/weekly-report; else DATA_DIR="$HOME/weekly-report-data"; fi
    [ "$INTERACTIVE" -eq 1 ] && DATA_DIR="$(ask "Data directory (weeks, database, git history)" "$DATA_DIR")"
fi
mkdir -p "$DATA_DIR" || die "cannot create $DATA_DIR"
DATA_DIR="$(cd "$DATA_DIR" && pwd)"
[ -w "$DATA_DIR" ] || die "$DATA_DIR is not writable by $(id -un)"

if [ -z "$CONFIG" ]; then
    if [ "$(id -u)" -eq 0 ]; then CONFIG=/etc/weekly-report.toml; else CONFIG="$DATA_DIR/weekly-report.toml"; fi
fi

if [ -z "$TZ_NAME" ]; then
    if [ -r /etc/timezone ]; then TZ_NAME="$(cat /etc/timezone)"
    elif [ -L /etc/localtime ]; then TZ_NAME="$(readlink /etc/localtime | sed 's|.*/zoneinfo/||')"
    else TZ_NAME=UTC
    fi
    [ "$INTERACTIVE" -eq 1 ] && TZ_NAME="$(ask "Timezone the team works in (decides which ISO week a report belongs to)" "$TZ_NAME")"
fi
"$PY" -c "import sys, zoneinfo; zoneinfo.ZoneInfo(sys.argv[1])" "$TZ_NAME" 2>/dev/null \
    || die "unknown timezone \"$TZ_NAME\" — give an IANA name such as Asia/Ho_Chi_Minh, and check the tzdata package is installed"

if [ -z "$BASE_URL" ]; then
    # The LAN address, because that is what colleagues type — EXCEPT when the server is bound to
    # loopback, where the LAN address is one nothing is listening on and every link built from it
    # would open nothing.
    case "$BIND" in
        127.*|localhost|::1) HOST_IP="$BIND" ;;
        *) HOST_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"; [ -n "$HOST_IP" ] || HOST_IP=127.0.0.1 ;;
    esac
    BASE_URL="http://$HOST_IP:$PORT"
    [ "$INTERACTIVE" -eq 1 ] && BASE_URL="$(ask "The address colleagues will type" "$BASE_URL")"
fi

# --- 3. backups off this machine ----------------------------------------------------------------

say "Backups"
if [ -z "$BACKUP_REMOTE" ] && [ "$INTERACTIVE" -eq 1 ]; then
    cat <<'EOF'
The data directory is a git repository: every accepted write is a commit. Pointing it at a
private repository of your own gives you a backup that survives this machine — clone it anywhere
and you can read every report with no server at all.

Make it a SECOND, PRIVATE repository. Not the one you cloned this code from: you will want to pull
code updates into that one, and pulling a code update into a repository full of your team's reports
is a bad afternoon.

Your database — accounts, passwords, sessions, the audit table — is NOT pushed. `db/` is in the
data directory's .gitignore, so only the weeks and week.py ever leave this machine.
EOF
    if yes_no "Set up a backup remote now? (you can add it to the config later)" "y"; then
        BACKUP_REMOTE="$(ask "Backup repository URL (e.g. git@github.com:you/weekly-report-data.git)" "")"
    else
        BACKUP_REMOTE="none"
    fi
fi
[ -z "$BACKUP_REMOTE" ] && BACKUP_REMOTE="none"

KEY=""
if [ "$BACKUP_REMOTE" != "none" ]; then
    case "$BACKUP_REMOTE" in
        -*) die "a backup remote must not start with '-'; git would read it as an option" ;;
    esac
    # An SSH remote needs a key the SERVICE USER can read without a passphrase, because neither a
    # nightly timer nor a web request can type one.
    if [ "${BACKUP_REMOTE#git@}" != "$BACKUP_REMOTE" ] || [ "${BACKUP_REMOTE#ssh://}" != "$BACKUP_REMOTE" ]; then
        if [ -n "$SSH_KEY" ]; then
            # One an administrator made themselves. That is the quieter option on a machine
            # running an endpoint-security agent: a process that generates a credential and then
            # immediately uses it to reach a host on the internet is a shape those agents are
            # built to notice, and there is no reason this script has to be the thing doing it.
            KEY="$(cd "$(dirname "$SSH_KEY")" 2>/dev/null && pwd)/$(basename "$SSH_KEY")"
            [ -f "$KEY" ] || die "--ssh-key $SSH_KEY is not a file"
            [ -r "$KEY" ] || die "--ssh-key $KEY is not readable by $(id -un)"
            MODE="$(stat -c '%a' "$KEY" 2>/dev/null || echo 600)"
            case "$MODE" in
                600|400) ;;
                *) echo "WARNING: $KEY is mode $MODE. ssh refuses a key others can read — chmod 600 it." ;;
            esac
            echo "using the key at $KEY"
        else
            KEY="$DATA_DIR/.ssh/backup_key"
            if [ ! -f "$KEY" ]; then
                if [ "$INTERACTIVE" -eq 1 ] \
                   && ! yes_no "Generate a deploy key here? (n = supply your own with --ssh-key)" "y"; then
                    die "no key: re-run with --ssh-key PATH, or --backup-remote none to skip backups for now"
                fi
                mkdir -p "$DATA_DIR/.ssh"; chmod 700 "$DATA_DIR/.ssh"
                ssh-keygen -q -t ed25519 -N "" -C "weekly-report backup on $(hostname)" -f "$KEY" \
                    || die "ssh-keygen failed"
                chmod 600 "$KEY"
            fi
        fi

        echo
        echo "Add this as a DEPLOY KEY WITH WRITE ACCESS on $BACKUP_REMOTE:"
        echo
        cat "$KEY.pub" 2>/dev/null \
            || echo "  (no $KEY.pub beside it — add the public half of the key you named)"
        echo
        [ "$INTERACTIVE" -eq 1 ] && ask "Press Enter once you have added it" "" >/dev/null
        # For the reachability test below ONLY. What the server and the timer use is the `ssh_key`
        # line written into the config: a variable exported here belongs to this shell and to
        # nothing that runs afterwards, which is exactly how a push that worked at setup fails
        # from the dashboard button.
        export GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
    fi

    if git ls-remote "$BACKUP_REMOTE" >/dev/null 2>&1; then
        echo "reached $BACKUP_REMOTE"
    else
        echo "WARNING: could not reach $BACKUP_REMOTE with that key."
        echo "         Setup continues and the remote is written into the config; fix the access"
        echo "         and press Back up now on the dashboard to try it."
    fi
fi

# --- writing it out ---------------------------------------------------------------------------------

say "Config"
write_config() {
    {
        echo "# Written by server/deploy/setup.sh. server/config.example.toml documents every key."
        echo
        echo "[server]"
        echo "bind = \"$BIND\""
        echo "port = $PORT"
        echo "base_url = \"$BASE_URL\""
        echo
        echo "[data]"
        echo "dir = \"$DATA_DIR\""
        echo
        echo "[time]"
        echo "timezone = \"$TZ_NAME\""
        if [ "$BACKUP_REMOTE" != "none" ]; then
            echo
            echo "[backup]"
            echo "remote = \"$BACKUP_REMOTE\""
            # The key path goes in the CONFIG, not in an environment variable, so that every door
            # uses it: the dashboard button, the nightly timer and the command line all read this
            # file. A variable exported in one shell is the version of this that fails from the
            # other two.
            [ -n "$KEY" ] && echo "ssh_key = \"$KEY\""
        fi
    } > "$CONFIG"
    chmod 600 "$CONFIG" 2>/dev/null || true
    echo "wrote $CONFIG"
}
if [ -e "$CONFIG" ]; then
    if [ "$INTERACTIVE" -eq 1 ] && yes_no "$CONFIG exists. Overwrite it?" "n"; then
        write_config
    else
        echo "kept the existing $CONFIG — check that [data] dir and [backup] remote are what you want"
    fi
else
    write_config
fi

# --- 4. the first manager ---------------------------------------------------------------------------

say "The first account"
if [ -z "$ADMIN" ] && [ "$INTERACTIVE" -eq 1 ]; then
    ADMIN="$(ask "Username for the first manager (lowercase, digits, underscore — no dashes)" "boss")"
fi
if [ -z "$ADMIN" ]; then
    echo "no --admin given; skipping. Make the first manager with:"
    echo "    $PY -m server.cli --config $CONFIG init-admin <name>"
else
    PASSWORD="$("$PY" -c 'import secrets; print(secrets.token_urlsafe(12))')"
    set +e
    # Down a pipe, never as an argument: an argument is readable by every account on this machine
    # in /proc/<pid>/cmdline and lands in your shell history.
    OUT="$(printf '%s\n' "$PASSWORD" \
        | "$PY" -m server.cli --config "$CONFIG" init-admin "$ADMIN" --password-stdin 2>&1)"
    RC=$?
    set -e
    if [ $RC -eq 0 ]; then
        echo
        echo "COPY THIS NOW — it is shown once and stored nowhere:"
        echo "    username: $ADMIN"
        echo "    password: $PASSWORD"
        echo
        echo "That account makes every other account, on /admin/users in the browser."
    elif printf '%s' "$OUT" | grep -q "already has accounts"; then
        echo "this instance already has accounts — nothing was created or changed."
    else
        die "init-admin failed: $OUT"
    fi
fi

# --- what you have now -------------------------------------------------------------------------------

cat <<EOF

Done. Start it with:

    $PY -m server --config $CONFIG

Then:
    sign in     $BASE_URL/login
    health      $BASE_URL/healthz
    data        $DATA_DIR      (weeks/, week.py, db/, and the git history — this is everything)
    back up     press "Back up now" on the dashboard, or:
                $PY -m server.cli --config $CONFIG backup${BACKUP_REMOTE:+ --push}
    stop it     Ctrl-C in this terminal. It shuts down cleanly and lets go of the data
                directory's lock; a write in flight either committed or did not happen.
    as a service  server/deploy/weekly-report.service — adjust the paths at the top and install
                it, then: systemctl start|stop|status weekly-report

The MCP endpoint is part of this server, on the same port and the same tokens — $BASE_URL/mcp.
There is nothing separate to start or stop, and /healthz says whether it came up.
EOF
[ "$BACKUP_REMOTE" = "none" ] && cat <<EOF

No backup remote is configured. Backups will land in $DATA_DIR/backups/, which is on the same disk
as the thing they are a backup of. Add [backup] remote to $CONFIG to get a copy off this machine —
server/README.md, "Getting the backup off this machine".
EOF
exit 0
