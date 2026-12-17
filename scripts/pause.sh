#!/bin/sh
# Not-Aus: WiSdom beantwortet keine Fragen mehr, sondern zeigt nur einen festen Hinweis.
# Die Website bleibt erreichbar, Claude wird nicht mehr gefragt, es entstehen keine Kosten.
# Sinnvoll z. B. bei falschen Antworten zu einem heiklen Thema, bis die Wissensbasis korrigiert ist.
#
#   ~/wiesel/scripts/pause.sh                       # Standardtext
#   ~/wiesel/scripts/pause.sh "Eigener Hinweistext"  # eigener Text
#
# Wieder einschalten: ~/wiesel/scripts/weiter.sh
set -e
cd "$(dirname "$(readlink -f "$0")")/.."
KB=$(grep -s '^WISDOM_KB_HOST_DIR=' .env | cut -d= -f2- | tr -d '\r')
KB=${KB:-./knowledge_base}
printf '%s\n' "${1:-}" > "$KB/.pause"
if curl -fsS localhost:8001/health | grep -q '"paused":true'; then
  echo "WiSdom ist pausiert. Jede Frage bekommt jetzt diesen Hinweis:"
  echo "  ${1:-(Standardtext: pausiert, Verweis auf das Studien-Service-Center)}"
else
  echo "ACHTUNG: WiSdom meldet sich NICHT als pausiert. Pfad zur Wissensbasis prüfen: $KB"
  exit 1
fi
echo "Wieder einschalten: ~/wiesel/scripts/weiter.sh"
