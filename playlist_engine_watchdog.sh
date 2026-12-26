#!/bin/sh

ENGINE_DIR="/home/tc/playlist_engine"
ENGINE_SCRIPT="$ENGINE_DIR/playlist_engine.py"
ENGINE_CONFIG="$ENGINE_DIR/playlist_engine_config.json"
ENGINE_LOG="$ENGINE_DIR/playlist_engine.log"
WATCHDOG_LOG="$ENGINE_DIR/playlist_engine_watchdog.log"
WATCHDOG_LOCKDIR="$ENGINE_DIR/.playlist_engine_watchdog.lock"
WATCHDOG_PIDFILE="$WATCHDOG_LOCKDIR/pid"
RATING_SYNC_SCRIPT="$ENGINE_DIR/sync_ratings.py"
RATING_SYNC_LOG="$ENGINE_DIR/rating_sync.log"
# Een keer per dag als vangnet; normaal draait de sync meteen na een bibliotheekscan.
RATING_SYNC_INTERVAL=86400
RATING_SYNC_SETTLE=120
PYTHON_BIN="/usr/local/bin/python3.11"
CHECK_INTERVAL=30
HEALTH_TIMEOUT=10
MAX_FAILED_CHECKS=2

# Muziekshare: zonder mount kan LMS geen enkel bestand openen ("File missing")
# en start er dus niets, terwijl de engine en Homey gewoon werken. Bij een koude
# start wil de CIFS-mount nog wel eens mislukken; mount_music.sh decodeert het
# URL-escaped wachtwoord uit netmounts.conf (mount.cifs weigert dat anders met
# STATUS_LOGON_FAILURE). De helper leest die config zelf (root via sudo), want
# netmounts.conf is niet leesbaar voor tc.
MOUNT_HELPER="$ENGINE_DIR/mount_music.sh"

# Ramdisk-bewaking: piCorePlayer draait volledig in RAM (/ en /var zijn tmpfs,
# samen ~830 MB). Op 26-12-2026 liep / vol doordat castbridge.log (debug-logging
# van de CastBridge) 750 MB werd; de OOM-killer schoot daarna slimserver.pl neer
# en was LMS uren weg. Deze controle ruimt de bridge-logs op zodra de tmpfs boven
# de drempel komt, zodat dat niet opnieuw gebeurt.
RAMLIMIT_PERCENT=80
CASTBRIDGE_LOG="/var/log/slimserver/castbridge.log"
ENGINE_LOG_MAX_BYTES=33554432
RAM_WARNED=0

timestamp() {
    date '+%Y-%m-%d %H:%M:%S'
}

log_line() {
    echo "$(timestamp) $*" >> "$WATCHDOG_LOG"
}

read_config_value() {
    key="$1"
    "$PYTHON_BIN" - "$ENGINE_CONFIG" "$key" <<'PY'
import json
import sys
from pathlib import Path

config = json.loads(Path(sys.argv[1]).read_text())
key = sys.argv[2]

if key == 'token':
    print(config.get('api', {}).get('token', ''))
elif key == 'port':
    print(config.get('api', {}).get('port', 8787))
PY
}

engine_running() {
    ps w | grep '[p]laylist_engine.py --config playlist_engine_config.json' >/dev/null 2>&1
}

engine_healthcheck() {
    if [ -n "$API_TOKEN" ]; then
        curl -fsS --max-time "$HEALTH_TIMEOUT" -H "X-API-Key: $API_TOKEN" "$HEALTH_URL" >/dev/null 2>&1
    else
        curl -fsS --max-time "$HEALTH_TIMEOUT" "$HEALTH_URL" >/dev/null 2>&1
    fi
}

check_ramdisk() {
    used=$(df -P / 2>/dev/null | tail -n 1 | awk '{print $5}' | tr -dc '0-9')
    if [ -n "$used" ] && [ "$used" -ge "$RAMLIMIT_PERCENT" ]; then
        if [ "$RAM_WARNED" = "0" ]; then
            log_line "Ramdisk is ${used}% full; clearing the bridge log and oversized engine log."
            RAM_WARNED=1
        fi
        : > "$CASTBRIDGE_LOG" 2>/dev/null
        rm -f "${CASTBRIDGE_LOG}.0" 2>/dev/null
        if [ -f "$ENGINE_LOG" ]; then
            size=$(wc -c < "$ENGINE_LOG" 2>/dev/null | tr -dc '0-9')
            if [ -n "$size" ] && [ "$size" -gt "$ENGINE_LOG_MAX_BYTES" ]; then
                tail -n 2000 "$ENGINE_LOG" > "$ENGINE_LOG.tmp" 2>/dev/null \
                    && mv "$ENGINE_LOG.tmp" "$ENGINE_LOG" 2>/dev/null
            fi
        fi
    else
        RAM_WARNED=0
    fi
}

stop_engine() {
    pkill -f 'playlist_engine.py --config playlist_engine_config.json' >/dev/null 2>&1 || true
}

start_engine() {
    if [ ! -x "$PYTHON_BIN" ] || [ ! -f "$ENGINE_SCRIPT" ] || [ ! -f "$ENGINE_CONFIG" ]; then
        log_line "Cannot start engine because python, script or config is missing."
        return 1
    fi

    cd "$ENGINE_DIR" || return 1
    nohup "$PYTHON_BIN" playlist_engine.py --config playlist_engine_config.json --log-level INFO >> "$ENGINE_LOG" 2>&1 < /dev/null &
    log_line "Started playlist engine with pid $!"
    return 0
}

if ! mkdir "$WATCHDOG_LOCKDIR" 2>/dev/null; then
    OLD_PID="$(cat "$WATCHDOG_PIDFILE" 2>/dev/null)"
    if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
        exit 0
    fi

    rm -rf "$WATCHDOG_LOCKDIR"
    mkdir "$WATCHDOG_LOCKDIR"
fi

echo $$ > "$WATCHDOG_PIDFILE"
# Let op: een handler op TERM/INT moet ook echt stoppen, anders negeert de
# watchdog een kill en blijven er meerdere instanties naast elkaar leven.
trap 'rm -rf "$WATCHDOG_LOCKDIR"' EXIT
trap 'exit 0' INT TERM

API_TOKEN="$(read_config_value token 2>/dev/null)"
API_PORT="$(read_config_value port 2>/dev/null)"
[ -n "$API_PORT" ] || API_PORT=8787
HEALTH_URL="http://127.0.0.1:${API_PORT}/api/health"

FAILED_CHECKS=0
MUSIC_MISSING=0
LAST_RATING_SYNC=0
SCAN_SEEN=0
SCAN_DONE_AT=0
RATING_SYNC_DUE=0
log_line "Watchdog started for $HEALTH_URL"

while :; do
    if ! engine_running; then
        log_line "Engine process missing; starting engine."
        start_engine
        FAILED_CHECKS=0
        sleep "$CHECK_INTERVAL"
        continue
    fi

    if engine_healthcheck; then
        FAILED_CHECKS=0
    else
        FAILED_CHECKS=$((FAILED_CHECKS + 1))
        log_line "Health check failed ($FAILED_CHECKS/$MAX_FAILED_CHECKS)."
        if [ "$FAILED_CHECKS" -ge "$MAX_FAILED_CHECKS" ]; then
            log_line "Restarting engine after repeated health check failures."
            stop_engine
            sleep 2
            start_engine
            FAILED_CHECKS=0
        fi
    fi

    # Ramdisk vol? Dan eerst ruimte maken: een volle tmpfs betekent OOM en een
    # neergeschoten LMS.
    check_ramdisk

    # Muziekshare: bij een mislukte mount bij de start komt hij hier binnen een
    # ronde alsnog terug. Zonder share speelt er niets, ook al is de engine gezond.
    if [ -x "$MOUNT_HELPER" ]; then
        if sudo -n "$MOUNT_HELPER" --check >/dev/null 2>&1; then
            MUSIC_MISSING=0
        else
            if [ "$MUSIC_MISSING" = "0" ]; then
                log_line "Music share is not mounted; trying to mount it."
                MUSIC_MISSING=1
            fi
            if sudo -n "$MOUNT_HELPER" 3 >/dev/null 2>&1; then
                log_line "Music share mounted."
                MUSIC_MISSING=0
            fi
        fi
    fi

    # Vul ontbrekende/gewijzigde ratings en verouderde genres aan vanuit de tags.
    # Dat gebeurt automatisch zodra een bibliotheekscan klaar is (met een korte
    # wachttijd zodat LMS zijn nasleep afmaakt), met een dagelijkse fallback.
    NOW=$(date +%s)
    if ps w | grep -q '[s]canner\.pl'; then
        SCAN_SEEN=1
    elif [ "$SCAN_SEEN" = "1" ]; then
        SCAN_SEEN=0
        SCAN_DONE_AT=$NOW
        RATING_SYNC_DUE=1
        log_line "Library scan finished; rating/genre sync scheduled."
    fi
    if [ $((NOW - LAST_RATING_SYNC)) -ge "$RATING_SYNC_INTERVAL" ]; then
        RATING_SYNC_DUE=1
        [ "$SCAN_DONE_AT" -gt "$NOW" ] && SCAN_DONE_AT=$NOW
    fi
    if [ "$RATING_SYNC_DUE" = "1" ] && [ -f "$RATING_SYNC_SCRIPT" ] \
        && [ $((NOW - SCAN_DONE_AT)) -ge "$RATING_SYNC_SETTLE" ] \
        && ! ps w | grep -q '[s]canner\.pl' \
        && ! ps w | grep -q '[s]ync_ratings\.py'; then
        LAST_RATING_SYNC=$NOW
        RATING_SYNC_DUE=0
        nohup "$PYTHON_BIN" -u "$RATING_SYNC_SCRIPT" --correct >> "$RATING_SYNC_LOG" 2>&1 < /dev/null &
        log_line "Started rating/genre sync (pid $!)."
    fi

    sleep "$CHECK_INTERVAL"
done