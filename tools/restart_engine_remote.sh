#!/bin/sh
# Herstart de playlist-engine met de huidige bestanden.
# Draait bewust als los script (niet inline via ssh): het zoekpatroon staat dan
# niet in de commandoregel van de SSH-sessie zelf.
cd /home/tc/playlist_engine || exit 1

# LET OP: dit script mag zichzelf niet raken. Een `ps | grep` op de scriptnaam
# matcht ook de shell die dit script aanroept (en dus je SSH-sessie), waardoor
# je je eigen verbinding omlegt. Commandoegels met " -c " horen bij zo'n
# shell-wrapper en slaan we over.
pids_for() {
    ps -o pid,args | grep "$1" | grep -v " -c " | awk '{print $1}'
}

echo "=== huidige processen ==="
ps -o user,pid,ppid,etime,args | grep -E "[p]laylist_engine_watchdog\.sh|[p]laylist_engine\.py --config" | grep -v " -c " | cut -c1-100

for p in $(pids_for "[p]laylist_engine_watchdog\.sh"); do
    echo "stop watchdog $p"
    kill "$p" 2>/dev/null || sudo kill "$p" 2>/dev/null
done
for p in $(pids_for "[p]laylist_engine\.py --config"); do
    echo "stop engine $p"
    kill "$p" 2>/dev/null || sudo kill "$p" 2>/dev/null
done
sleep 3
for p in $(ps -o pid,args | grep -E "[p]laylist_engine_watchdog\.sh|[p]laylist_engine\.py --config" | grep -v " -c " | awk '{print $1}'); do
    echo "SIGKILL $p"
    kill -9 "$p" 2>/dev/null || sudo kill -9 "$p" 2>/dev/null
done
sleep 1

echo "=== oude sessies wissen ==="
python3.11 -c "import sqlite3; c=sqlite3.connect('playlist_engine_state.db'); n=c.execute('select count(*) from sessions').fetchone()[0]; c.execute('delete from sessions'); c.execute('delete from history'); c.commit(); c.close(); print('%d sessies verwijderd' % n)"

echo "=== nieuwe watchdog starten ==="
rm -rf .playlist_engine_watchdog.lock 2>/dev/null || sudo rm -rf .playlist_engine_watchdog.lock
nohup ./playlist_engine_watchdog.sh >/dev/null 2>&1 &
sleep 10
ps -o user,pid,ppid,etime,args | grep -E "[p]laylist_engine_watchdog\.sh|[p]laylist_engine\.py --config" | grep -v " -c " | cut -c1-100
tail -n 3 playlist_engine_watchdog.log
