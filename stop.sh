#!/bin/bash
# Stop Crude Oil Mini paper trading on the Raspberry Pi. It stays off, also after a reboot, until ./restart.sh.
set -euo pipefail

sudo systemctl disable --now crude-paper.timer
sudo systemctl stop crude-paper.service
echo "Paper trading stopped. Start it again with ./restart.sh"
