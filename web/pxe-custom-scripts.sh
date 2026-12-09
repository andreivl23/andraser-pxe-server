#!/bin/sh

set -eu

if [ ! -f "$rootmnt/etc/systemd/system/andraser-log.service" ]; then
    exit 0
fi

scripts="$rootmnt/opt/andraser/pxe-scripts"
drop_in="$rootmnt/etc/systemd/system/andraser-log.service.d"

umask 077
mkdir -p "$scripts" "$drop_in"
cp /andraser-pxe-scripts/*.sh "$scripts/"
cat >"$drop_in/pxe-scripts.conf" <<'EOF'
[Service]
ExecStartPost=-/bin/sh -c 'echo ANDRASER_SCRIPTS_DIR=/opt/andraser/pxe-scripts >> /run/andraser-env'
EOF
