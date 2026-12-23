#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CDP_URL="${BROWSER_CDP_URL:-http://127.0.0.1:9222}"

if ! curl -sf --max-time 5 "${CDP_URL}/json/version" > /dev/null; then
  echo "ALERTA WATCHDOG: Chrome CDP (${CDP_URL}) não responde."
  exit 1
fi

DISK_USE=$(df -P "${REPO_DIR}/data" | awk 'NR==2 {gsub("%",""); print $5}')
if [ "$DISK_USE" -gt 90 ]; then
  echo "ALERTA WATCHDOG: Uso de disco em ${DISK_USE}%."
  exit 1
fi

echo '{"wakeAgent": false}'
