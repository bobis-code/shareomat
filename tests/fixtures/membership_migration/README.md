# Referenz 0.6.12, eingefroren auf Schema 18

`v18_clean.db.gz` ist die Datenbank, die am 16.11.2026 **mit dem Code von 0.6.12** (Commit
`f605360`) in Schema 17 erzeugt wurde. Am 28.11.2026 wurde sie **mit dem Code von 0.6.35**
(`b600803`) einmal auf Schema 18 migriert und so eingefroren (`make_v18_with_0635.py`). Damals galt die Migration 17 → 18
noch, also mit dem Stichtag 16.11.2026 wie im früheren Test.

Seit Schema 19 migriert Shareomat nur noch von Schema 18 (ADR-0014). Die Dateien in Schema 17,
die erwarteten Ergebnisse von 0.6.12 und `tests/test_membership_migration.py` entfielen mit dem
Code der Migration 17 → 18. Den Nachweis dieser Migration hat 0.6.13 bis 0.6.35 geführt; er
steht in der Versionsgeschichte.

Die Datenbank enthält:

* 6 Teilnehmer in allen Stadien: Papier- und Upload-Unterschrift, gemeldet ohne Bestätigung,
  bestätigt und ausgetreten;
* vier Vertragsversionen: v1 Gründung, v2 Vertragsänderung, v3 «mit Zustimmung aller»,
  v4 zurückgezogen und archiviert;
* eine freigegebene Abrechnung März 2026.

`tests/test_participant_workflow_0613.py` migriert eine Kopie beim Start auf Schema 19 und prüft
damit Korrekturen und die Checkliste. `inbox/*.csv` sind die alten Messwerte; sie dienen dort
nur noch als Pfad.

Alle Daten sind erfunden: Teilnehmer `p…`/`c_…`, Messpunkte `CH…TEST0n`, Adressen
`example.ch`.
