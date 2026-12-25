#!/bin/bash
# Install or restart Crude Oil Mini trading (paper, or live if .env says so) on the Raspberry Pi. Also run this after a git pull.
# Safe during an evening: the run resumes from its recorded prices.
set -euo pipefail
cd "$(dirname "$0")"

if systemctl is-active --quiet mcx-comm; then
    echo "WARNING: the old gold engine (mcx-comm) is still running. Check for an open gold position, then:"
    echo "  sudo systemctl disable --now mcx-comm"
fi

# The service was called crude-paper until 25 December 2026. Two services would both trade.
if systemctl cat crude-paper.timer >/dev/null 2>&1; then
    sudo systemctl disable --now crude-paper.timer
    sudo systemctl stop crude-paper.service
    sudo rm -f /etc/systemd/system/crude-paper.service /etc/systemd/system/crude-paper.timer
fi

sudo cp deploy/crude-orb.service deploy/crude-orb.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable crude-orb.timer
sudo systemctl restart crude-orb.timer      # starts the run at 16:50 on weekdays
sudo systemctl restart crude-orb.service    # resumes now, or exits at once outside trading hours

sleep 3
echo ""
systemctl list-timers crude-orb.timer --no-pager
echo ""
sudo journalctl -u crude-orb -n 15 --no-pager
echo ""
echo "Follow the logs: sudo journalctl -u crude-orb -f"
