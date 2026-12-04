#!/bin/sh
# Mount de muziekshare (/mnt/music) zoals piCorePlayer hem kent.
#
# piCorePlayer bewaart het CIFS-wachtwoord URL-escaped in netmounts.conf
# (bijv. "...%21" voor "!"). mount.cifs weigert dat met STATUS_LOGON_FAILURE
# (dmesg: cifs_mount failed w/return code = -13), daarom decoderen we het hier.
#
# Wordt gebruikt door bootlocal.sh (vroeg, met een paar pogingen) en door de
# watchdog (elke ronde wanneer de share ontbreekt).
#
# Gebruik: mount_music.sh [pogingen]      (standaard 1, 3 s tussen pogingen)
#          mount_music.sh --check          (alleen controleren: 0 = gemount)

CONF=/usr/local/etc/pcp/netmounts.conf
ATTEMPTS=${1:-1}

[ -f "$CONF" ] || { echo "geen $CONF"; exit 1; }

MPOINT="/mnt/$(sed -n 's/^NETMOUNTPOINT=//p' "$CONF")"
[ "$MPOINT" != "/mnt/" ] || { echo "geen mountpoint in $CONF"; exit 1; }

if [ "$ATTEMPTS" = "--check" ]; then
    mount | grep -q " $MPOINT "
    exit $?
fi

mount | grep -q " $MPOINT " && exit 0

MSTYPE=$(sed -n 's/^NETMOUNTFSTYPE=//p' "$CONF")
MSRV=$(sed -n 's/^NETMOUNTIP=//p' "$CONF")
MSHARE=$(sed -n 's/^NETMOUNTSHARE=//p' "$CONF")
MUSER=$(sed -n 's/^NETMOUNTUSER=//p' "$CONF")
MOPTS=$(sed -n 's/^NETMOUNTOPTIONS=//p' "$CONF")
MPASS=$(sed -n 's/^NETMOUNTPASS=//p' "$CONF" |
    sed 's/%21/!/g; s/%25/%/g; s/%20/ /g; s/%23/#/g; s/%26/\&/g')

# De cifs-module is bij een koude start soms nog niet geladen; dan faalt de
# mount met "unknown filesystem type".
modprobe cifs >/dev/null 2>&1 || true

i=0
while [ "$i" -lt "$ATTEMPTS" ]; do
    i=$((i + 1))
    mount -t "$MSTYPE" "//$MSRV/$MSHARE" "$MPOINT" \
        -o "username=$MUSER,password=$MPASS,$MOPTS" >/dev/null 2>&1
    if mount | grep -q " $MPOINT "; then
        echo "$MPOINT gemount na $i poging(en)"
        exit 0
    fi
    [ "$i" -lt "$ATTEMPTS" ] && sleep 3
done

echo "$MPOINT mount mislukt"
exit 1
