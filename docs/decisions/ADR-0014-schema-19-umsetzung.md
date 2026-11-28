# ADR-0014: Schema 19 – Umsetzung des Umbaus der Datenbank

## Status

Angenommen (28.11.2026, Entscheid des Betreibers zu den Abweichungen von ADR-0012). Gebaut mit
der Version, die Schema 19 einführt.

Verhältnis zu anderen ADRs:

* **ADR-0012:** Punkt 3 (Messpunkt-Zuordnung) und Punkt 16 (Migration) werden hier genauer
  gefasst; in Punkt 3 weicht die Zuordnung bewusst ab (siehe Entscheidung 2).
* **ADR-0001:** unverändert gültig. Freigegebene Läufe und Belege werden Feld für Feld übernommen,
  nie neu gerechnet.
* **ADR-0009:** Die Mitgliedschaft bleibt, wie sie ist. Neu ist nur, dass der Messpunkt seine
  eigene Zuordnung mit Zeitraum hat.

## Kontext

ADR-0012 hat den Umbau von Schema 18 auf Schema 19 beschlossen. Beim Feinplan (Kapitel 19 des
Arbeitsdokuments) zeigten sich Punkte, die so nicht umsetzbar sind oder die der Betreiber anders
entschieden hat:

* Eine Mitgliedschaft entsteht erst, wenn ein Teilnehmer einem Vertrag zugeordnet wird.
  Teilnehmer in der Aufnahme haben schon Messpunkte, aber noch keine Mitgliedschaft.
* «Inaktiv» bei Teilnehmern und Messpunkten heisst in Schema 18: an keinem Tag abgerechnet und in
  Listen ausgeblendet. Ein Datum dazu gibt es nicht.
* Ohne Vertrag gibt es nach ADR-0012 Punkt 2 keinen Preis. Der Modus «ohne Vertrag, Preis aus
  dem Tarif» fällt damit weg.
* Eine Migration, die sich beim Start selbst ausführt, hat keinen Schritt, in dem jemand etwas
  bestätigt.

## Entscheidung

1. **Ein Schema 19 in einer Version** (Entscheid des Betreibers, 28.11.2026). Es gibt keine
   Aufteilung in mehrere Schema-Schritte.
2. **Die Messpunkt-Zuordnung verweist auf den Teilnehmer, nicht auf die Mitgliedschaft**
   (`meter_assignments`: Messpunkt, Teilnehmer, von, bis, Grund).
   * Es gibt keine Überschneidung je Messpunkt. Tage, die in einer freigegebenen Abrechnung
     stecken, lassen sich nicht mehr ändern.
   * Ob am Tag eine gültige Mitgliedschaft besteht, prüft die Berechtigung wie bisher.
   * Ein Mieterwechsel ist ein anderer Teilnehmer. Abgerechnet wird jeder Tag beim Teilnehmer
     dieses Tages.
3. **«Aktiv» wird zu «archiviert»** (`archived_at`) bei LEG, Teilnehmern und Messpunkten.
   * Die Migration erfindet kein Datum. Inaktive Teilnehmer und Messpunkte bekommen keine
     Zuordnung. Damit werden sie wie bisher an keinem Tag abgerechnet und bleiben in den Listen
     ausgeblendet.
   * Archivieren verlangt, dass die Zuordnung vorher beendet ist.
4. **Ohne veröffentlichten Vertrag wird nicht abgerechnet.**
   * Der Preis eines Tages ist der der Vertragsversion in Kraft.
   * `tariffs` entfällt. Tarif-Formulare und der Tarifschritt im Einrichtungsassistenten
     entfallen ebenfalls.
   * Der Netztarif war nur ein Kontrollwert und wurde nie verrechnet. Er entfällt.
5. **Die Migration prüft die Preise Tag für Tag.**
   * Weicht der Preis eines Tarifs von seiner Vertragsversion ab, bricht die Migration ab. Das
     gilt auch, wenn Schema 18 an einem abgerechneten Tag eines Laufs einen anderen Tarif nahm,
     als der Vertrag vorgibt.
   * Ein Tarif ohne Vertrag (B3) wird im Bericht gemeldet und nicht übernommen. Er bleibt in der
     Sicherung vor der Migration. Er führt nicht zum Abbruch.
6. **Migriert wird nur von Schema 18.** Ältere Dateien weist Shareomat mit einer Meldung ab:
   zuerst 0.6.35 installieren und einmal starten.
7. **Ablauf der Migration:**
   * Gelesen wird die geprüfte Sicherungskopie, die neue Datei entsteht unter `migration/<Zeit>/`.
   * Eine zweite, unabhängige Ableitung vergleicht jeden Wert. Dazu kommen Zählung je Tabelle,
     `foreign_key_check` und `integrity_check`.
   * Der Bericht (JSON und HTML) enthält keine Personendaten.
   * Alles grün: Die neue Datei ersetzt die alte. Die geprüfte Kopie bleibt als
     `shareomat.before-schema-19-from-18-<Zeit>.db`.
   * Nicht grün: Nichts wird umgestellt, und beide Kopien werden wieder gelöscht. Shareomat
     startet im Wartungsmodus mit dem Bericht und sonst nichts.
8. **Übernommene Läufe** behalten ihren Fingerabdruck. Dieser trägt die Version 1.
   * Bei ihnen wird verglichen, was jeder Teilnehmer abgerechnet bekam, und welche Quelldateien
     galten.
   * Werte je Messpunkt und Tag haben sie nicht. Nachrechnen ist verboten (ADR-0001).
   * Ein Entwurf aus Schema 18 muss vor der Freigabe neu berechnet werden.
9. **Neu eingefroren mit jedem Lauf:**
   * Preisabschnitte (`billing_run_prices`);
   * Werte je Teilnehmer und Messpunkt (`billing_record_meters`);
   * Werte je Messpunkt und Tag (`billing_meter_days`).
   Die Energie ist exakt (Decimal aus dem gelieferten Wert).
10. **Bewusst später, weil es nur Code ohne Schemaänderung ist:**
    * die LEG als Angabe jeder Funktion, die LEG in der Adresse und die Rechte pro LEG (P8);
    * die Umbenennung der Python-Namen (`participant_id` → `participant_code`) (P8);
    * die SDAT-Tabellen in `metering.db` und die neue Freigabesperre mit Revisionszählern (P5).
      Die Spalte `communities.data_revision` gibt es schon.
    * `meter_readings`, solange die Prognose sie liest (P9).

## Begründung

* Die Zuordnung an den Teilnehmer verliert keine Information (Teilnehmer in der Aufnahme). Die
  Prüfung über die Mitgliedschaft bleibt unverändert.
* Kein erfundenes Datum: «Inaktiv» ohne Zuordnung ergibt an jedem Tag dieselbe Abrechnung wie in
  Schema 18.
* Nachgewiesen mit der eingefrorenen synthetischen Testdatenbank (`tests/test_migration19.py`)
  und mit Ergebnissen, die der eingefrorene Code von 0.6.35 berechnet hat
  (`tests/fixtures/schema18_synthetic/reference_0635.json.gz`):
  * an 730 Tagen dieselbe Berechtigung;
  * in jedem Monat dieselben kWh und CHF je Teilnehmer, dieselbe Geldbilanz, dieselben
    Prüfpunkte und Quelldateien;
  * Abbruch bei jeder eingebauten Abweichung, das Original bleibt unverändert.

## Konsequenzen

* Tests ohne Vertrag erhalten ihren Preis über eine veröffentlichte Testvertragsversion
  (`tests/contract_price.py`).
* Die Messpunktliste einer Abrechnungszeile enthält nur noch die an diesen Tagen berechtigten
  Messpunkte. Früher standen alle aktiven Messpunkte des Teilnehmers darin.
* Ein Rückweg auf Schema 18 geht nur über die Kopie vor der Migration oder über die Sicherung.

## Betroffene Dateien

* `shareomat/database/schema.py`, `shareomat/database/sqlite.py`,
  `shareomat/database/migration19/`
* `shareomat/database/meter_assignments.py`, `meters.py`, `participants.py`, `community.py`,
  `tariffs.py`, `setting_keys.py`, `setting_store.py`, `billing.py`, `billing_eligibility.py`,
  `invoicing.py`, `contract_versions.py`, `participant_contract.py`
* `main.py`, `shareomat/web/maintenance.py`
* `tests/test_migration19.py`, `tests/contract_price.py`
