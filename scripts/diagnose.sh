#!/bin/bash
# Problemdiagnose: prüft alles, was WiSdom zum Laufen braucht, und sagt, wo es klemmt.
# Ändert nichts. Aufruf: ~/wiesel/scripts/diagnose.sh
cd "$(dirname "$(readlink -f "$0")")/.."
KB=$(grep -s '^WISDOM_KB_HOST_DIR=' .env | cut -d= -f2- | tr -d '\r'); KB=${KB:-./knowledge_base}
REPORTS="$HOME/wiesel-reports"
PROBLEME=0
ok()   { printf '  \033[32m✓\033[0m %s\n' "$1"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$1"; }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$1"; PROBLEME=$((PROBLEME+1)); }
alter_h() { echo $(( ( $(date +%s) - $(stat -c %Y "$1") ) / 3600 )); }

echo "WiSdom-Diagnose – $(date '+%d.%m.%Y %H:%M')"
echo
echo "Server und WiSdom"
STATUS=$(docker ps --filter name=wiesel-backend --format '{{.Status}}' 2>/dev/null)
if [ -z "$STATUS" ]; then bad "WiSdom läuft nicht. Lösung: ~/wiesel/scripts/neustart.sh"
elif echo "$STATUS" | grep -q unhealthy; then bad "WiSdom läuft, reagiert aber nicht ($STATUS). Lösung: ~/wiesel/scripts/neustart.sh"
else ok "WiSdom läuft ($STATUS)"; fi
HEALTH=$(curl -fsS -m 10 localhost:8001/health 2>/dev/null)
if [ -z "$HEALTH" ]; then bad "WiSdom antwortet nicht auf Port 8001"
else
  echo "$HEALTH" | grep -q '"db":"connected"' && ok "Datenbank erreichbar" || bad "Datenbank nicht erreichbar – docker logs --tail 50 wiesel-backend ansehen"
  if echo "$HEALTH" | grep -q '"llm":"connected"'; then ok "Letzte Anfrage an Claude war erfolgreich"
  else bad "Letzte Anfrage an Claude ist fehlgeschlagen: Guthaben in der Claude Console prüfen (Kosten/Guthaben), sonst API-Schlüssel oder Modell in backend/.env"; fi
  echo "$HEALTH" | grep -q '"paused":true' && warn "WiSdom ist pausiert (Not-Aus aktiv). Aufheben: ~/wiesel/scripts/weiter.sh"
fi
systemctl is-active --quiet cloudflared && ok "Cloudflare-Tunnel läuft" || bad "Cloudflare-Tunnel läuft nicht. Lösung: sudo systemctl restart cloudflared"
CODE=$(curl -s -o /dev/null -m 15 -w '%{http_code}' https://wisdom.chatbot-wiso.de/health)
case "$CODE" in
  200) ok "Website von außen erreichbar" ;;
  000) warn "Website von hier aus nicht prüfbar (Netz der VM). Im Browser testen: https://wisdom.chatbot-wiso.de/chat" ;;
  *)   bad "Website antwortet von außen mit Fehler $CODE" ;;
esac

echo
echo "System"
VOLL=$(df --output=pcent / | tail -1 | tr -dc '0-9')
[ "$VOLL" -lt 85 ] && ok "Festplatte zu ${VOLL}% belegt" || bad "Festplatte zu ${VOLL}% voll. Aufräumen: docker system prune -f"
[ -f /var/run/reboot-required ] && warn "Updates warten auf einen Neustart: bei Gelegenheit sudo reboot (WiSdom startet von selbst wieder)" || ok "Kein Neustart nötig"

echo
echo "Nächtliche Jobs"
for f in mensa-woche.md wetter-heute.md; do
  if [ -f "$KB/$f" ]; then
    H=$(alter_h "$KB/$f")
    [ "$H" -le 30 ] && ok "$f ist ${H} h alt" || bad "$f ist ${H} h alt – die Crawler laufen nicht. Log: tail ~/wiesel-reports/crawl.log"
  else bad "$f fehlt"; fi
done
for log in cron.log backup.log quellen.log crawl.log; do
  if [ -f "$REPORTS/$log" ]; then
    H=$(alter_h "$REPORTS/$log")
    [ "$H" -le 30 ] && ok "$log zuletzt vor ${H} h geschrieben" || warn "$log zuletzt vor ${H} h geschrieben – läuft der Job? crontab -l"
  else warn "$log fehlt"; fi
done
LETZTES_BACKUP=$(ls -t "$REPORTS"/db-backups/* 2>/dev/null | head -1)
[ -n "$LETZTES_BACKUP" ] && ok "Letztes Datenbank-Backup: $(basename "$LETZTES_BACKUP")" || bad "Kein Datenbank-Backup gefunden"

echo
echo "Fehler in den letzten 24 Stunden"
N=$(docker logs --since 24h wiesel-backend 2>&1 | grep -cE "ERROR|CRITICAL|Traceback")
if [ "$N" -eq 0 ]; then ok "Keine"
else warn "$N Fehlermeldungen. Die letzten:"; docker logs --since 24h wiesel-backend 2>&1 | grep -E "ERROR|CRITICAL" | tail -5 | cut -c1-200 | sed 's/^/      /'; fi

echo
if [ "$PROBLEME" -eq 0 ]; then echo "Ergebnis: alles in Ordnung."
else echo "Ergebnis: $PROBLEME Problem(e). Hilft die genannte Lösung nicht: Notfall-Ablauf im Übergabedokument."; fi
