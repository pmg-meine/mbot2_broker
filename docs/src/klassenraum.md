# Kurzanleitung für die Schul-IT

Pro Raum läuft ein Broker auf dem Terminalserver. Alle Benutzer verwenden
denselben lokalen Port. Jeder Browser-Tab erhält eine eigene Sitzung.

1. Python ab 3.11 installieren und den geprüften Projektstand in einer
   virtuellen Umgebung mit `python -m pip install .` einrichten. Für den
   Dienst ein eigenes Konto mit eingeschränkten Rechten verwenden.
2. Für WSS `examples/windows.json` oder `examples/linux.json` als `config.json`
   kopieren. Die genaue HTTPS-Origin des Editors ohne Pfad eintragen.
   Bei gemeinsam genutzten Domains erhalten alle dort gehosteten Anwendungen
   Zugriff. Eine eigene Domain für den Editor ist vorzuziehen.
3. Den Browser an `127.0.0.1:8765` binden. Für die iPads einen im Schul-WLAN
   erreichbaren Namen mit Port als `advertised_endpoint` angeben, etwa
   `wss://raum1.schule.example:8766`. Nur TCP 8766 aus dem iPad-Netz
   freigeben. Bei einem lokalen TLS-Proxy stattdessen dessen Port freigeben.
4. Für WSS an beiden Zugängen vertrauenswürdige Zertifikate bereitstellen. Die
   SAN-Einträge müssen zur Loopback-IP bzw. zum beworbenen Namen passen.
   Die Schul-CA auf Server und iPads als vertrauenswürdig einrichten.
   Private Schlüssel nur für Dienstkonto und Administration lesbar machen.
5. Als Dienstkonto `mbot2-broker config validate --config config.json`
   und danach `mbot2-broker run --config config.json` ausführen.
   Für den Dauerbetrieb die WinSW- oder systemd-Vorlage unter `examples/`
   anpassen. Im Dienst absolute Pfade verwenden.
6. In zwei Benutzersitzungen je einen QR-Code erzeugen und mit
   unterschiedlichen iPads scannen. Getrennte Ausgabe und die
   Wiederverbindung nach kurzer WLAN-Unterbrechung prüfen.

Ein Code gilt standardmäßig höchstens 120 Sekunden und nur einmal.
Nach einer Unterbrechung bleiben 60 Sekunden zur Wiederaufnahme.
Bei Fehlern zuerst DNS, Uhrzeit, Zertifikatskette, Firewall und WLAN-Isolation
prüfen. Die lokalen Dienstprotokolle enthalten minütliche Summen.
Keine QR-Codes oder Zugangsdaten in Fehlermeldungen aufnehmen.
Neustarts zwischen den Unterrichtsstunden planen, da alle Sitzungen enden.

## Ohne Zertifikate im vertrauenswürdigen LAN

Nur in einem ausdrücklich vertrauenswürdigen Netz einsetzen. Beide
Verbindungen sind **unverschlüsselt**. Wer den Verkehr abfangen kann,
kann Zugangsdaten, Programme, Konsolenausgaben und Roboterbefehle lesen
oder ändern. In gemeinsam genutzten oder unsicheren Netzen WSS verwenden.

1. `mbot2-broker config generate --tls-mode disabled > raum.json` ausführen.
   In Windows PowerShell 5 die Ausgabe mit `| Set-Content -Encoding ascii raum.json` speichern.
2. In `raum.json` die Beispiel-IP `192.168.1.23` an beiden Stellen durch
   die feste LAN-Adresse des jeweiligen Raumservers ersetzen. Nur TCP 8766
   aus dem iPad-Netz freigeben. Die Toolbox verbindet sich lokal mit
   `ws://127.0.0.1:8765`. Die Freigabe für `https://pmg-meine.github.io`
   gilt für alle Projekte auf dieser Origin.
3. `mbot2-broker config validate --config raum.json` und anschließend
   `mbot2-broker run --config raum.json` ausführen. Die Warnung und
   die Adressen prüfen. Den QR-Code mit der iPad-App scannen und die
   Raumadresse prüfen. Beide Anwendungen benötigen Protokoll 0.2.0.

Die Standardkonfiguration bleibt auf Loopback beschränkt. Es gibt keinen
automatischen Wechsel von WSS auf WS.

## Desktop und Unterrichtsübersicht

Für den Unterricht den Dienst vorher beenden. Im geschützten Benutzerkonto
der Lehrkraft einmal pro Raum `mbot2-broker gui --config config.json`
starten und angemeldet bleiben. Die Anwendung startet den Broker selbst.
Unter Windows die Python-Komponente Tcl/Tk, unter Linux z. B. `python3-tk`
oder bei Arch `tk` installieren. Mit `python -m tkinter` prüfen.
Der normale Dienst mit `run` benötigt keine grafische Oberfläche und öffnet
keinen Webzugang zur Übersicht.

**Open dashboard** öffnet die schreibgeschützte Übersicht im Browser.
Eine Zeile auswählen, um Verbindungen und Datenverkehr zu prüfen.
**Copy dashboard link** kopiert den geheimen Zugangslink. Nur vertraulich
weitergeben und die Zwischenablage vor anderen Benutzern schützen.
Der Browser entfernt das Fragment aus der Adresszeile und speichert den
Schlüssel für diesen Tab. **Regenerate secret** sperrt sofort alle alten
Links und trennt die Zuschauer. Schülersitzungen laufen weiter. Ein
Neustart beendet dagegen alle Sitzungen und erzeugt einen neuen Schlüssel.

Standardmäßig ist die Übersicht nur lokal über `127.0.0.1:8767` erreichbar.
Für weitere Geräte im Lehrer-Netz im Hauptobjekt der JSON-Datei ergänzen
und Beispielwerte ersetzen.

```json
"dashboard": {
  "host": "192.168.1.23",
  "port": 8767,
  "advertised_endpoint": "https://lehrkraft.schule.example:8767",
  "certificate": "C:/ProgramData/mBot2/dashboard.pem",
  "private_key": "C:/ProgramData/mBot2/dashboard-key.pem"
}
```

Den Namen im Zertifikat und DNS prüfen. Nur autorisierten Geräten TCP 8767
freigeben. Die Einstellung ist unabhängig von der TLS-Konfiguration der
iPads. HTTP ohne Zertifikate nur in einem isolierten, vertrauenswürdigen
LAN mit privater IP und ausdrücklich gesetztem `"allow_insecure_lan": true`
verwenden. Dabei lassen sich Schlüssel und Sitzungsdaten mitlesen oder
verändern.

## Schulprofil und automatische Raumerkennung

Die Beispieldatei `mbot2_broker/resources/school.json` für zwei Räume
enthält nur erfundene Daten. Für den Test im isolierten, vertrauenswürdigen
LAN die Vorlage mit `mbot2-broker config generate --school --tls-mode disabled > schule.json`
erzeugen. Die Verbindungen sind **unverschlüsselt**. In gemeinsam genutzten
Netzen `tls.mode` auf `direct` setzen, alle Adressen für die iPads auf
`wss://` umstellen und die vier Zertifikats- und Schlüsselpfade wie in der
Windows-Vorlage eintragen. Schlüssel je Server getrennt bereitstellen.

1. In `schools` die Schul-ID, den Namen, die exakten WLAN-Namen
   (`wifi_ssids`) und alle Räume (`classrooms`) mit stabiler ID, Namen und
   vollständiger Broker-Adresse eintragen. Nur private IPv4-Adressen oder
   lokale IPv6-Adressen aus `fc00::/7` verwenden. Bei DNS-Namen müssen alle
   Antworten diese Bedingung erfüllen. Keine Kennwörter aufnehmen.
   Die JSON-Datei als UTF-8 speichern und unter Windows bei Bedarf
   `PYTHONUTF8=1` setzen. Die Datei mit echten Daten nicht ins Git übernehmen.
2. Dieselbe Datei auf beiden Terminalservern einsetzen. Die Browser bleiben
   auf `127.0.0.1:8765`. Die Origin des Editors ausdrücklich freigeben.
   Nur den Raumport (im Beispiel TCP 8766) aus dem iPad-Netz zulassen.
   `endpoints.bridge.host` muss im Schulbetrieb auf Loopback bleiben.
   Diese Einstellung dient als Rückfall, falls kein Raum passt.
3. `mbot2-broker config validate --config schule.json` ausführen. Beim
   Start vergleicht der Broker die lokalen IP-Adressen mit den Raumadressen.
   `10.10.1.20` wählt Computerraum A, `10.10.1.21` Computerraum B.
   Ein Treffer bestimmt die lokale Bindung, den Port und die bekannt
   gegebene Adresse. Bei mehreren Treffern im Fenster auswählen oder
   `--room school-demo/room-b` zur Prüfung und zum Start ergänzen.
   Nur lokale Treffer sind zulässig.
4. Bei **Standalone · no matching room** bleiben beide Schülerzugänge auf
   Loopback. Keine Kopplung mit dem Beispielziel durchführen. IP-Adressen
   prüfen und neu starten. Ohne `schools` bleibt der bisherige Einzelbetrieb
   erhalten.
5. Mit `mbot2-broker gui --config schule.json` starten. **Show school QR code**
   zeigt genau ein Schulprofil mit allen Räumen. Auf dem iPad scannen,
   WLAN-Namen und Ziele prüfen und das Speichern bestätigen. Nach einer
   Adressänderung dieselbe Schul-ID verwenden und das Ersetzen bestätigen.
   Das Profil darf höchstens 2.048 UTF-8-Bytes umfassen. Die Kopplung mit
   einem Roboter erfordert einen eigenen, kurz gültigen Code.

Auch `mbot2-broker run --config schule.json` unterstützt die Anmeldung ohne
Dashboard. Jeder angemeldete Browser-Tab und jedes ungekoppelte iPad hat
eine eigene Zeile **Classroom**. **Waiting** bedeutet, dass die Kopplung
angefordert wurde. **Paired** zählt zwei Geräte in einer Zeile. Während
**Reconnecting** zählen nur noch verbundene Geräte. Die Anmeldung gewährt
keinen Zugriff auf die Liste oder auf Roboter. Nach einem Neustart können
sich die Geräte erneut anmelden. Die Kopplung muss neu erfolgen.
