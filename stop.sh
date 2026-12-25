#!/bin/bash
# Stop Crude Oil Mini trading (paper or live) on the Raspberry Pi. It stays off, also after a reboot, until ./restart.sh.
set -euo pipefail
cd "$(dirname "$0")"

log="data/crude_live/$(TZ=Asia/Kolkata date +%F).jsonl"
if [ -f "$log" ] && grep -q '"event": "send"' "$log" && ! grep -q '"event": "settled"' "$log"; then
    echo "WARNING: a LIVE trade may be open. After this stop, nothing watches the target or the square-off."
    echo "Check positions and orders in Kite and close them yourself."
fi

sudo systemctl disable --now crude-paper.timer
sudo systemctl stop crude-paper.service
echo "Trading stopped. Start it again with ./restart.sh"
