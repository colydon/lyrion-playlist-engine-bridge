#!/bin/sh
# put other system startup commands here

GREEN="\033[1;32m"

echo
echo "${GREEN}Running bootlocal.sh..."

if [ -d /home/tc/lms_plugin/PlaylistEngineBridge ]; then
    mkdir -p /usr/local/slimserver/Plugins/PlaylistEngineBridge
    cp -R /home/tc/lms_plugin/PlaylistEngineBridge/. /usr/local/slimserver/Plugins/PlaylistEngineBridge/
fi

# ---------------------------------------------------------------------------
# Playlist engine watchdog.
#
# LET OP: deze start moet BOVEN de pcp_startup-regel staan. Die regel is
# "pcp_startup.sh | tee -a /var/log/pcp_boot.log" en dat blokkeert voor altijd:
# LMS en de bridges erven de pipe en houden hem open, dus tee komt nooit klaar
# en bootlocal.sh komt nooit verder. Alles wat daaronder staat wordt dus nooit
# uitgevoerd.
# ---------------------------------------------------------------------------
WATCHDOG=/home/tc/playlist_engine/playlist_engine_watchdog.sh
ENGINE_DIR=/home/tc/playlist_engine

# ---------------------------------------------------------------------------
# Wachten tot netwerk, DNS en klok klaar zijn.
#
# LMS bepaalt bij de start zijn eigen IP (UDP-truc naar een vast adres) en leest
# op dat moment de DNS-configuratie. Start LMS voordat eth0/DHCP klaar is, dan:
#  - blijft het eigen IP "127.0.0.1" (IPDetect probeert het maar 5x, 60 s uit
#    elkaar), waardoor de serverinstellingen vanaf het LAN 403 geven, en
#  - kan de Last.fm-scrobbler niets meer opzoeken ("Couldn't resolve IP address
#    for: post.audioscrobbler.com") tot de volgende herstart.
# Dat ging op 5/6 december 2026 precies zo mis na een reboot. De CIFS-mount
# hieronder heeft het netwerk net zo hard nodig, dus we wachten één keer, vooraf.
# ---------------------------------------------------------------------------
wait_for_network() {
    tries=0
    while [ "$tries" -lt 60 ]; do
        gateway=$(route -n 2>/dev/null | awk '$1 == "0.0.0.0" {print $2; exit}')
        if ifconfig eth0 2>/dev/null | grep -q "inet addr:" \
           && [ -n "$gateway" ] && ping -c1 -W2 "$gateway" >/dev/null 2>&1 \
           && nslookup post.audioscrobbler.com >/dev/null 2>&1; then
            year=$(date +%Y)
            if [ "$year" -ge 2024 ]; then
                echo "$(date '+%Y-%m-%d %H:%M:%S') bootlocal: netwerk/DNS/klok klaar na ${tries}s" >> "$ENGINE_DIR/boot.log"
                return 0
            fi
        fi
        tries=$((tries + 2))
        sleep 2
    done
    echo "$(date '+%Y-%m-%d %H:%M:%S') bootlocal: netwerk/DNS/klok niet klaar na 120s; LMS start nu toch" >> "$ENGINE_DIR/boot.log"
}

wait_for_network

# ---------------------------------------------------------------------------
# Muziekshare (/mnt/music) voor LMS en de engine.
# piCorePlayer bewaart het CIFS-wachtwoord URL-escaped (%21) en mount.cifs
# weigert dat met STATUS_LOGON_FAILURE; mount_music.sh decodeert het en mount
# met een paar pogingen. Zonder deze mount zegt LMS bij elk nummer "File
# missing" en start er niets: de engine en Homey doen het dan wel, maar er is
# niets om af te spelen. De watchdog probeert het daarna elke ronde opnieuw.
# ---------------------------------------------------------------------------
if [ -x "$ENGINE_DIR/mount_music.sh" ]; then
    "$ENGINE_DIR/mount_music.sh" 10 >/dev/null 2>&1
    if mount | grep -q " /mnt/music "; then
        echo "$(date '+%Y-%m-%d %H:%M:%S') bootlocal: /mnt/music gemount" >> "$ENGINE_DIR/boot.log"
    else
        echo "$(date '+%Y-%m-%d %H:%M:%S') bootlocal: /mnt/music mount mislukt (watchdog probeert opnieuw)" >> "$ENGINE_DIR/boot.log"
    fi
fi

if [ -x "$WATCHDOG" ]; then
    if ps w | grep '[p]laylist_engine_watchdog.sh' >/dev/null 2>&1; then
        echo "$(date '+%Y-%m-%d %H:%M:%S') bootlocal: watchdog draait al" >> "$ENGINE_DIR/boot.log"
    else
        # Het slotbestand wordt mee-geback-upt en kan dus van een vorige boot zijn.
        rm -rf "$ENGINE_DIR/.playlist_engine_watchdog.lock"
        # Als tc starten: anders maakt de engine als root bestanden aan
        # (lock/pid, log, state-db) waar een handmatige herstart als tc
        # niet meer bij kan.
        su tc -c "cd $ENGINE_DIR && nohup ./playlist_engine_watchdog.sh >/dev/null 2>&1 &"
        echo "$(date '+%Y-%m-%d %H:%M:%S') bootlocal: watchdog gestart" >> "$ENGINE_DIR/boot.log"
    fi
fi

#pCPstart------
/usr/local/etc/init.d/pcp_startup.sh 2>&1 | tee -a /var/log/pcp_boot.log
#pCPstop------
