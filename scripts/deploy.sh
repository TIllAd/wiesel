#!/bin/sh
# Update auf der VM einspielen: neuesten Stand holen, Container neu bauen und starten.
# Aufruf: ~/wiesel/scripts/deploy.sh
set -e
cd "$(dirname "$(readlink -f "$0")")/.."
git pull --ff-only
docker compose up -d --build --remove-orphans
# Der Code ist als Ordner eingebunden; ein Neustart stellt sicher, dass er neu geladen wird.
docker compose restart wiesel-backend
sleep 10
docker compose ps
curl -fsS localhost:8001/health && echo
# Alten Build-Cache aufräumen (sonst wächst er mit jedem Update um einige 100 MB).
docker builder prune -f --filter until=168h >/dev/null
docker image prune -f >/dev/null
