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
