#!/bin/sh
# WiSdom neu starten, ohne neuen Code zu holen. Erster Schritt, wenn die Website
# „Bad gateway“ zeigt oder WiSdom hängt. Danach scripts/diagnose.sh.
cd "$(dirname "$(readlink -f "$0")")/.."
docker compose up -d
docker compose restart wiesel-backend
echo "Warte 15 Sekunden, bis WiSdom bereit ist …"
sleep 15
if curl -fsS localhost:8001/health >/dev/null; then
  echo "WiSdom läuft wieder."
else
  echo "WiSdom antwortet noch nicht. Jetzt ~/wiesel/scripts/diagnose.sh ausführen."
  exit 1
fi
