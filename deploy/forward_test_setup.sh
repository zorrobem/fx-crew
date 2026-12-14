#!/usr/bin/env bash
# Start the watch-only forward test of lw_breakout on the server (no orders are ever sent).
# Run on the server from the repo folder:   bash deploy/forward_test_setup.sh
set -euo pipefail
UNIT=/etc/systemd/system/fxcrew.service
cd "$(dirname "$0")/.."

git pull --ff-only

line=$(grep '^ExecStart=' "$UNIT") || { echo "STOP: no ExecStart in $UNIT"; exit 1; }
case "$line" in *--watch-only*) ;; *) echo "STOP: the service is not in --watch-only mode. Nothing changed."; exit 1;; esac
py=$(echo "${line#ExecStart=}" | awk '{print $1}')
"$py" -c "import fxcrew.strategies.crowd, fxcrew.broker.shadow, fxcrew.forward" || { echo "STOP: code check failed"; exit 1; }

case "$line" in
  *lw_breakout*) echo "lw_breakout is already in the service." ;;
  *--strategies*) cp "$UNIT" "$UNIT.bak"; sed -i '/^ExecStart=/ s/--strategies /--strategies lw_breakout /' "$UNIT"
                  echo "Added lw_breakout (backup: $UNIT.bak)." ;;
  *) echo "STOP: no --strategies in ExecStart. Nothing changed."; exit 1 ;;
esac

grep '^ExecStart=' "$UNIT"
systemctl daemon-reload
systemctl restart fxcrew
echo "Restarted. Waiting 90 seconds for the first check..."
sleep 90
systemctl --no-pager --lines=0 status fxcrew | head -3
tail -n 15 journal/live.log
