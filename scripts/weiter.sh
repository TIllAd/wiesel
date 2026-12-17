#!/bin/sh
# Hebt den Not-Aus (scripts/pause.sh) wieder auf: WiSdom beantwortet Fragen wieder normal.
set -e
cd "$(dirname "$(readlink -f "$0")")/.."
KB=$(grep -s '^WISDOM_KB_HOST_DIR=' .env | cut -d= -f2- | tr -d '\r')
KB=${KB:-./knowledge_base}
rm -f "$KB/.pause"
if curl -fsS localhost:8001/health | grep -q '"paused":false'; then
  echo "WiSdom antwortet wieder normal."
else
  echo "ACHTUNG: WiSdom meldet sich weiterhin als pausiert oder antwortet nicht. Pfad prüfen: $KB"
  exit 1
fi
