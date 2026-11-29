# ADR-0026: Automatische Sicherung

## Status

Angenommen (30.11.2026). Umsetzung von Konzept 14.5 und TODO «Automatische Sicherung» (Schritt
P11, dritter Teil). Gebaut in 0.6.50.

Verhältnis zu anderen ADRs:

* **ADR-0025:** Eine automatische Sicherung lässt sich wie jede andere wiederherstellen.
* **ADR-0010:** Die Rohdatensicherung der Swisseldex-Originale ist davon unabhängig. Dort wird nie
  gelöscht.

## Kontext

* Sicherungen gab es nur von Hand («Sicherung erstellen»). Bisher löschte Shareomat nie eine
  Sicherung.
* Konzept 14.5 verlangt eine automatische Sicherung mit einer Anzahl aufbewahrter Sicherungen.
  Welche gelöscht werden dürfen, war offen.

## Entscheidung

Entscheide des Betreibers vom 30.11.2026:

1. **Aus nach dem Update.** Eingeschaltet wird sie auf **Einstellungen → Sicherung**. Das gilt
   sofort, ohne Neustart.
2. **Täglich ab 02:00 Uhr** (Ortszeit, einstellbar). Lief Shareomat zu dieser Zeit nicht, holt er
   die Sicherung am selben Tag nach. Schlägt sie fehl, folgt der nächste Versuch eine Stunde später.
3. **14 automatische Sicherungen bleiben** (einstellbar, 1 bis 365).
4. **Gelöscht werden nur automatische Sicherungen.**
   * Sie heissen `shareomat-sicherung-auto-<Zeit>.zip`. Von Hand erstellte
     (`shareomat-sicherung-<Zeit>.zip`) löscht Shareomat nie.
   * Gelöscht wird die älteste zuerst und erst, nachdem eine neue Sicherung geschrieben und geprüft
     ist. Schlägt eine Sicherung fehl, wird nichts gelöscht.
   * Mindestens eine automatische Sicherung bleibt immer.
   * Jede Löschung steht im Änderungsprotokoll.
5. **Die Messdaten sind davon nicht betroffen.** Jede Sicherung ist eine vollständige Kopie (auch
   `metering.db` mit allen Messwerten von Anfang an). Eine alte Sicherung zu löschen, entfernt keinen
   Messwert: `metering.db` wird nie gekürzt, die Originale auf dem Netzwerkspeicher bleiben.
6. **Sichtbar:**
   * Letzter Lauf, Ergebnis und gelöschte Anzahl stehen auf der Seite.
   * Ein Fehler erscheint als Warnung auf jeder Seite, bis die nächste Sicherung gelingt.
   * Einstellungen, Sicherungen und Löschungen stehen im Änderungsprotokoll.
7. **Ein Ort für jede Sicherung:** `shareomat/backup_job.py` (`make_backup`), für den Knopf und den
   Zeitplan. Beim geordneten Stopp darf eine laufende Sicherung fertig werden.

## Nicht Teil dieser Entscheidung

* Sicherung auf einen zweiten Ort (z. B. den Netzwerkspeicher). Der Sicherungsordner bleibt der
  eingestellte (HA: `/share/shareomat/backups`).
* Aufbewahrungsregeln für die Messdaten selbst.

## Konsequenzen

* Der Sicherungsordner wächst nicht mehr unbegrenzt, wenn nur automatisch gesichert wird.
* Wer eine bestimmte Sicherung länger braucht, erstellt sie von Hand oder kopiert sie weg.

## Betroffene Dateien

* `shareomat/database/auto_backup.py`, `shareomat/backup_job.py`, `shareomat/database/backup.py`
  (`automatic`, `prune_automatic_backups`), `shareomat/database/setting_keys.py`, `main.py`
  (`_auto_backup_once`, `_auto_backup_daily`)
* `shareomat/web/pages/settings.py`, `shareomat/web/templates/settings/edit.html`
* Tests: `tests/test_auto_backup_p11.py`
