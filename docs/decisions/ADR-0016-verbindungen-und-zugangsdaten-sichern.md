# ADR-0016: Verbindungen in der Weboberfläche und «Zugangsdaten sichern»

## Status

Angenommen (28.11.2026, Entscheide des Betreibers zur Rangfolge und zur Verschlüsselung). Gebaut in
0.6.38 (Schritt P7 des Umbaus nach ADR-0012).

Verhältnis zu anderen ADRs:

* **ADR-0012 Punkt 10:** Hier wird die Einrichtung über die Weboberfläche umgesetzt. Profile mit
  Namen und die Zuordnung zu einer LEG folgen mit P8.

## Kontext

* Ohne Home Assistant gibt es keine Add-on-Optionen. Damit Shareomat eigenständig verwaltbar ist,
  müssen sich die Verbindungen auch in der Weboberfläche einrichten lassen.
* Das Add-on schreibt jeden Abschnitt seiner Optionen vollständig, auch ausgeschaltet und mit
  Standardwerten. Shareomat sieht deshalb nicht, ob der Betreiber einen Wert gesetzt hat.
* Zugangsdaten gehören nicht in die Datensicherung (ADR-0012 Punkt 10). Für den Umzug auf einen
  neuen Rechner braucht es deshalb einen eigenen Weg.

## Entscheidung

1. **Seite «Verbindungen»** (System) für drei Verbindungen:
   * E-Mail-Versand (SMTP);
   * Swisseldex;
   * MQTT.

   Einstellungen liegen in `installation_settings` bzw. `community_settings`: Swisseldex pro LEG
   (E4), die übrigen für die Installation. Passwörter liegen im Geheimnisspeicher
   (`secrets.json`), nie in der Datenbank.
2. **Rangfolge (Entscheid des Betreibers):** Umgebungsvariable, dann Add-on-Option bzw.
   Konfigurationsdatei, dann Weboberfläche, dann Standardwert.
   * Ein Abschnitt aus Optionen bzw. Datei gilt als gesetzt, wenn er eingeschaltet ist oder einen
     Benutzer nennt.
   * Ein gesetzter Abschnitt wird mit Herkunft angezeigt und ist hier nicht änderbar.
   * Ein ausgeschalteter, leerer Abschnitt des Add-ons überlässt die Verbindung der
     Weboberfläche.
3. **Wirkung:** SMTP gilt sofort, Swisseldex und MQTT nach einem Neustart. Die Seite sagt das
   beim Speichern.
4. **Passwörter:**
   * Die Seite zeigt nur «hinterlegt» oder «nicht hinterlegt» und die Herkunft.
   * Ersetzen und Löschen verlangen das Passwort erneut (`secrets.change`).
   * Im Audit-Protokoll stehen sie ohne Wert.
5. **«Zugangsdaten sichern»** schreibt die in der Weboberfläche hinterlegten Geheimnisse als
   **eine Datei**, verschlüsselt mit einer Passphrase (Entscheid des Betreibers):
   * der Schlüssel aus der Passphrase mit scrypt (Python-Standardbibliothek, N=2^15, r=8, p=1);
   * AES-256-GCM aus der Bibliothek `cryptography`, neue Abhängigkeit;
   * das Dateiformat als zusätzliche authentifizierte Daten;
   * die Passphrase mindestens 12 Zeichen.

   Kein eigenes Verfahren. Die Datei kommt in den Sicherungsordner, im Add-on
   `/share/shareomat/backups`.
   * Zurückgeholt wird sie über eine Auswahl aus diesem Ordner. Ein Datei-Upload im Browser
     braucht es nicht.
   * Herunterladen geht nur mit kurz vorher bestätigtem Passwort.
   * Werte aus Add-on-Option oder Umgebung werden nicht mitgesichert; sie kommen mit diesen
     Quellen zurück.

## Konsequenzen

* Die Bibliothek `cryptography` kommt ins Add-on-Image. Für Alpine gibt es fertige Pakete.
* Eine Verbindung, die heute in den Add-on-Optionen eingeschaltet ist, bleibt dort führend.
  Wer sie in der Weboberfläche führen will, schaltet sie in den Optionen aus.
* Eine falsche Passphrase und eine veränderte Datei ergeben dieselbe Fehlermeldung, ohne
  jeden Wert.

## Betroffene Dateien

* `shareomat/database/connection_settings.py`, `shareomat/credentials_file.py`,
  `shareomat/secret_store.py`, `shareomat/config.py`, `shareomat/database/setting_keys.py`
* `shareomat/web/pages/connections.py`, `shareomat/web/templates/connections/edit.html`,
  `shareomat/web/server.py`, `shareomat/web/navigation.py`, `shareomat/security/permissions.py`
* `main.py`, `requirements.txt`, `ha_addon/requirements.txt`
* `tests/test_connections_p7.py`
