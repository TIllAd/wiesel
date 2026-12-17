#!/bin/sh
# Ubuntu-Updates für den Server einspielen (zweimal im Jahr, z. B. vor Semesterbeginn).
# Sicherheitsupdates kommen ohnehin nachts automatisch; dieses Skript holt alles andere.
# WiSdom selbst aktualisiert scripts/deploy.sh, nicht dieses Skript.
set -e
echo "Spiele Ubuntu-Updates ein (kann 5–20 Minuten dauern, nicht abbrechen) …"
sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get -y upgrade
sudo apt-get -y autoremove
if [ -f /var/run/reboot-required ]; then
  echo
  echo "Für einige Updates muss der Server neu starten. WiSdom ist dabei etwa eine Minute weg."
  printf "Jetzt neu starten? [j/N] "
  read antwort
  case "$antwort" in
    j|J|ja|Ja)
      echo "Starte neu. Die Verbindung bricht gleich ab."
      echo "In 2 Minuten neu anmelden und ~/wiesel/scripts/diagnose.sh ausführen."
      sudo reboot
      ;;
    *)
      echo "Kein Neustart. Spätestens in der Nacht um 02:30 startet der Server selbst neu."
      ;;
  esac
else
  echo "Fertig, kein Neustart nötig."
  "$(dirname "$(readlink -f "$0")")/diagnose.sh"
fi
