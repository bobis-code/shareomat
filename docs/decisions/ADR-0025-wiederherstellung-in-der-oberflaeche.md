# ADR-0025: Wiederherstellung in der Oberfläche, ausgeführt beim nächsten Start

## Status

Angenommen (29.11.2026). Umsetzung von Konzept 15.3 (Schritt P11, zweiter Teil).
Gebaut in 0.6.48.

Verhältnis zu anderen ADRs:

* **ADR-0012 (Wartungsmodus und Migration):** Eine Sicherung mit älterem Schema migriert der
  Start wie bei jedem Update.
* **ADR-0016 (Zugangsdaten sichern):** Zugangsdaten sind nicht in der Sicherung. Daran ändert
  sich nichts.

## Kontext

* Seit 0.6.32 gibt es `restore_backup()` und `python -m shareomat.restore`. Beides verlangt,
  dass Shareomat gestoppt ist. Im HA-Add-on gibt es keine Kommandozeile für den Betreiber.
* Im laufenden Betrieb halten Webserver, Swisseldex-Empfang und Emsomat-Takt die Datenbank
  offen. Ein Austausch der Datei unter laufenden Verbindungen ist nicht sicher.
* Konzept 15.3: Wiederherstellung auch in der Oberfläche, nur für den Installations-Admin, mit
  Passwortbestätigung, nur in einen leeren Ordner oder nach vollständigem Zur-Seite-Legen.

## Entscheidung

1. **Anfordern statt sofort austauschen.** Auf **Einstellungen → Sicherung** wählt der
   Installations-Admin eine Sicherung aus dem Sicherungsordner.
   * Das Passwort ist **jedes Mal** nötig, nicht nur nach 10 Minuten.
   * Die Sicherung wird sofort vollständig geprüft, auf einer entpackten Kopie, die danach
     gelöscht wird. Es sind dieselben Prüfungen wie bei der Wiederherstellung. Eine fehlerhafte
     Sicherung wird nicht angefordert.
   * Die Anforderung liegt als `wiederherstellung-angefordert.json` neben der Datenbank: Name,
     Pfad, SHA-256 der Datei, Zeitpunkt, Benutzer. Anforderung und Rücknahme stehen im
     Änderungsprotokoll.
   * Bis zum Neustart steht auf jeder Seite eine Warnung. Die Anforderung lässt sich
     zurücknehmen.
2. **Ausgeführt beim nächsten Start**, bevor irgendetwas die Datenbank öffnet (vor der
   Schema-Prüfung und Migration).
   * Die Anforderung wird zuerst entfernt. Eine fehlschlagende Wiederherstellung wiederholt sich
     damit nicht bei jedem Start.
   * Hat sich die Datei seit der Anforderung verändert (anderer SHA-256), lehnt der Start ab.
   * Danach läuft `restore_backup()` unverändert: alles prüfen, den bisherigen Stand nach
     `vor-wiederherstellung-<Zeit>/` legen, alle Sitzungen beenden, Audit-Eintrag.
   * Das Ergebnis steht in `wiederherstellung-ergebnis.json` und auf der Seite. Eine Ablehnung
     erscheint zusätzlich als Warnung.
3. **Alles oder nichts beim Zur-Seite-Legen.** Lässt sich eine Datei nicht verschieben (z. B. weil
   ein Prozess sie offen hält), kommt das schon Verschobene zurück. Die Wiederherstellung bricht mit
   einer klaren Meldung ab. Vorher konnte ein halb verschobener Stand übrig bleiben.
4. **Kein Hochladen** in dieser Stufe. Eine Sicherung von einem anderen Rechner wird in den
   Sicherungsordner kopiert (HA: über Samba nach `share/shareomat/backups`).

## Nicht Teil dieser Entscheidung

* Hochladen einer Sicherung über den Browser (grosse Dateien, eigener Upload-Weg).
* Automatischer Neustart durch Shareomat selbst.

## Konsequenzen

* Was zwischen Anforderung und Neustart geändert wird, liegt nach der Wiederherstellung nur noch
  in `vor-wiederherstellung-<Zeit>/`. Die Warnung auf jeder Seite sagt das.
* Nach der Wiederherstellung gelten die Benutzer und Passwörter aus der Sicherung.

## Betroffene Dateien

* `shareomat/database/backup.py` (`_verified_copy`, `_move_aside`, `check_backup`,
  `request_restore`, `pending_restore`, `cancel_restore`, `run_requested_restore`,
  `last_restore_result`), `main.py` (`_run_requested_restore`)
* `shareomat/web/pages/settings.py`, `shareomat/web/templates/settings/edit.html`
* `docs/local-setup.md`
* Tests: `tests/test_restore_ui_p11.py`
