#!/bin/bash
# Install or restart Crude Oil Mini trading (paper, or live if .env says so) on the Raspberry Pi. Also run this after a git pull.
# Safe during an evening: the run resumes from its recorded prices.
set -euo pipefail
cd "$(dirname "$0")"

if systemctl is-active --quiet mcx-comm; then
    echo "WARNING: the old gold engine (mcx-comm) is still running. Check for an open gold position, then:"
    echo "  sudo systemctl disable --now mcx-comm"
fi

sudo cp deploy/crude-paper.service deploy/crude-paper.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable crude-paper.timer
sudo systemctl restart crude-paper.timer      # starts the run at 16:50 on weekdays
sudo systemctl restart crude-paper.service    # resumes now, or exits at once outside trading hours

sleep 3
echo ""
systemctl list-timers crude-paper.timer --no-pager
echo ""
sudo journalctl -u crude-paper -n 15 --no-pager
echo ""
echo "Follow the logs: sudo journalctl -u crude-paper -f"
