# ADR-0021: Verbrauchsprognose aus den SDAT-Daten, keine Kopie `meter_readings` mehr

## Status

Angenommen (29.11.2026). Erster Teil von Schritt P9 des Umbaus nach ADR-0012 (Konzept 11.4).
Gebaut in 0.6.43.

Verhältnis zu anderen ADRs:

* **ADR-0008, ADR-0015:** Die Regel «welcher Wert gilt» bleibt dieselbe. Neu ist, dass die
  Prognose sie auch nutzt.
* **ADR-0004:** Inhalt und Form von `LEG/DemandForecast` an Emsomat bleiben gleich.
* **ADR-0012 Punkt 8:** Damit ist der letzte Rest des CSV-Wegs weg.

## Kontext

* Die Verbrauchsprognose für Emsomat las die letzten 8 Wochen aus `meter_readings`.
* Gefüllt wurde die Tabelle früher vom CSV-Lauf und zuletzt nur noch als Nebenwirkung einer
  Abrechnungsvorschau. Ohne Vorschau gab es keine Werte, und damit keine Prognose.
* Die Tabelle war eine Kopie ohne LEG-Bezug. Sie wurde bei jeder Vorschau überschrieben.

## Entscheidung

1. **Quelle der Prognose:** `sdat_store.official_consumption_readings()`.
   * Sie liest den gemessenen Verbrauch (E66, Richtung Bezug, Energieart Total) jedes Messpunkts
     der LEG aus `metering.db`.
   * Es gilt dieselbe Regel «welcher Wert gilt» wie in der Abrechnung, mit späterer Lieferung und
     Storno.
   * Die Berechnung der Prognose selbst (`compute_leg_demand_forecast`) ist unverändert.
2. **`load_official_values`** kann dafür nur eine Richtung und eine Energieart lesen. Die Regel
   wirkt ohnehin je Fluss, das Ergebnis ist also dasselbe.
3. **Keine Kopie mehr:**
   * Die Abrechnungsvorschau schreibt nichts mehr. Der Parameter `persist_readings` entfällt.
   * Das Modul `shareomat/database/meter_readings.py` entfällt.
   * Neue Datenbanken bekommen die Tabelle `meter_readings` nicht mehr.
4. **Bestehende Datenbanken behalten die Tabelle unverändert.** Shareomat liest und schreibt sie
   nicht mehr, löscht sie aber auch nicht.
   * Sie kann noch Werte aus der Zeit des CSV-Wegs enthalten.
   * Ob sie gelöscht wird, entscheidet der Betreiber. Das wäre ein eigener Schritt.

## Nicht Teil dieser Entscheidung

* **MQTT- und Emsomat-Verbindungen je LEG** (Konzept 11.4, zweiter Teil von P9): folgen.
* **Prognose je LEG:** Die Prognose rechnet weiterhin für die erste LEG. Pro LEG folgt sie mit
  den Verbindungen je LEG.
* Assumption (Konzept 11.4): Die SDAT-Daten kommen einige Tage verzögert. Für ein Muster nach
  Wochentag und Tageszeit über 8 Wochen genügt das. Needs verification im Betrieb.

## Konsequenzen

* Die Prognose hat Werte, sobald SDAT-Lieferungen importiert sind, auch ohne Abrechnungsvorschau.
* Die Abrechnungsvorschau und die Freigabeprüfung lesen nur noch. Nichts wird nebenbei
  geschrieben.

## Betroffene Dateien

* `shareomat/database/sdat_store.py` (`official_consumption_readings`, Filter in
  `load_official_values`), `main.py` (`_maybe_recompute_demand_forecast`)
* `shareomat/database/billing.py`, `shareomat/database/schema.py`,
  `shareomat/database/meter_readings.py` (entfernt)
* Tests: `tests/test_forecast_from_metering_p9.py`; angepasst: `test_billing_atomicity.py`,
  `test_live_core.py`, `test_sdat_import_and_billing.py`, `test_swisseldex_bestandsschutz.py`,
  `test_migration19.py`, `tests/synthetic/schema18.py`; entfernt: `test_database_meter_readings.py`
