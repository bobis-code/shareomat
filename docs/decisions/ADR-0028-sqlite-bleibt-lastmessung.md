# ADR-0028: SQLite bleibt; Lastmessung mit 1000 Teilnehmern

## Status

Angenommen (29.11.2026). Abschluss von Schritt P12 und Entscheid E14 des Umbaukonzepts. Die
Beschleunigung der Abrechnung ist in 0.6.52 gebaut.

Verhältnis zu anderen ADRs:

* **ADR-0012 (Umbau):** E14 «SQLite bleibt» war unter Vorbehalt dieser Messung entschieden.
* **ADR-0021:** Die Messwert-Kopie `meter_readings` fällt weg, die Abrechnung liest aus
  `metering.db`.

## Kontext

* E15 legt Zielwerte fest, unter anderem: Monatsvorschau für 1000 Teilnehmer unter 2 Minuten,
  Sicherung unter 5 Minuten, keine Vermischung bei mehreren LEGs.
* Die Messung sollte auf dem HA-Host laufen. **Entscheid des Betreibers vom 29.11.2026: nur auf
  dem Entwicklungsrechner.** Der HA-Host ist nicht gemessen.

## Messung

Entwicklungsrechner: Windows, 32 GB RAM, Python 3.13. Daten künstlich (`tests/synthetic/load.py`):
1000 Teilnehmer, 1100 Messpunkte, Monatslieferungen E66 und E31.

**Vor der Beschleunigung, 24 Monate SDAT:**

| Schritt | 1 LEG mit 1000 Teilnehmern | 3 LEGs mit je rund 333 |
|---|---|---|
| Datenmenge | `shareomat.db` 22 MB, `metering.db` 1969 MB | 22 MB, 1976 MB |
| Monatsvorschau | **838 s** | 64 s, 148 s, 147 s |
| Vorschau aller 3 LEGs gleichzeitig | – | 203 s, keine Vermischung ✓ |
| Freigabe mit Nachrechnung | 852 s | 113 s, 147 s, 145 s |
| Alle Belege erstellen | 23 s ✓ | je 7 s ✓ |
| Sicherung (ZIP mit `metering.db`, komprimiert, geprüft) | 91 s ✓ | 56 s ✓ |

**Ursache:** Das Profil zeigt, dass **SQLite nicht der Engpass** ist. Das Lesen aus `metering.db`
ist ein kleiner Teil der Zeit. Die Zeit geht in die Python-Verarbeitung:

1. Für jeden der rund 3 Millionen Viertelstundenwerte wurde die ganze Zuordnung «Messpunkt →
   Teilnehmer» des Tages neu sortiert. Darum wuchs die Dauer viel stärker als die Zahl der
   Teilnehmer.
2. Die Prüfung der Monatslieferung las den Monat ein zweites Mal aus `metering.db` und danach
   die Monatslieferung ein drittes Mal.

**Nach der Beschleunigung (0.6.52), 2 Monate SDAT** (die Länge der Geschichte ändert die
Monatsrechnung nicht; die Abfragen greifen über Indizes):

| Schritt | 1 LEG mit 1000 Teilnehmern | Ziel (E15) |
|---|---|---|
| Monatsvorschau | **224 bis 351 s** (zwei Läufe) | < 120 s ❌ |
| Freigabe mit Nachrechnung | 268 s | – |
| Alle Belege erstellen | 15 s | ✓ |
| Sicherung | 4,5 s bei 164 MB `metering.db` | < 5 min ✓ |

* Mit 500 Teilnehmern dauert die Vorschau 91 s. Sie wächst also immer noch stärker als die Zahl
  der Teilnehmer. Ohne die automatische Speicherbereinigung von Python ist sie nur 16 % schneller;
  das ist nicht die Hauptursache.
* Die Vorschau hält alle Viertelstundenwerte eines Monats gleichzeitig als einzelne
  Python-Objekte, in mehreren Schichten nacheinander (gelesene Werte, Kanäle, Messwerte, Zuteilung,
  Abrechnung). Der Arbeitsspeicher dabei ist nicht gemessen; der Versuch lieferte keinen Wert.
  Needs verification, vor allem für kleine Rechner.
* Die Sicherungen sind hier sehr klein (16 MB ZIP für 2 GB `metering.db`), weil die künstlichen
  Werte immer gleich sind. Echte Werte lassen sich weniger stark packen; das ZIP wird grösser und
  die Sicherung dauert länger.

## Entscheidung

1. **SQLite bleibt** (E14 bestätigt). Kein Wechsel der Datenbanktechnologie. Die Aufteilung in
   `shareomat.db` und `metering.db` bleibt.
2. **Beschleunigung in 0.6.52**, das Ergebnis bleibt Franken für Franken gleich:
   * Die Zuordnung wird einmal pro Tag sortiert statt einmal pro Wert.
   * Die Prüfung der Monatslieferung nimmt die Werte, die die Abrechnung schon gelesen hat.
   * Die Monatslieferung wird nur noch einmal gelesen, wenn Werte aus Tageslieferungen dabei sind.
3. **Das Ziel «unter 2 Minuten für 1000 Teilnehmer» ist nicht erreicht.** Entscheid des
   Betreibers vom 29.11.2026: So akzeptiert. 1000 Teilnehmer in einer LEG ist ein sehr hohes Ziel;
   die heutige LEG ist weit kleiner.
4. **Späterer eigener Schritt:** Abrechnung Messpunkt für Messpunkt statt den ganzen Monat auf
   einmal im Speicher. Das ist ein Umbau des geldkritischen Kerns. Er braucht einen eigenen
   Nachweis, dass jedes Ergebnis gleich bleibt, und wird erst gemacht, wenn eine LEG diese Grösse
   erreicht.

## Konsequenzen

* Für LEGs bis einige hundert Teilnehmer bleibt die Monatsrechnung im Bereich von Sekunden bis
  wenigen Minuten.
* Der HA-Host ist nicht gemessen. Auf einem kleinen Rechner (z. B. Raspberry Pi) sind die Zeiten
  länger, und der Arbeitsspeicher kann bei sehr grossen LEGs knapp werden. Needs verification,
  falls dort eine grosse LEG abgerechnet wird.

## Betroffene Dateien

* `shareomat/database/billing.py` (`compute_billing_preview`, `_collect_official_for_period`,
  `_official_monthly_basis`)
* `tests/synthetic/load.py` (mehrere LEGs, gleichzeitige Vorschau mit Prüfung auf Vermischung,
  echte Sicherung, Grösse beider Datenbanken)
