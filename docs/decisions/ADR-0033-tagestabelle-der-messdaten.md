# ADR-0033: Tagestabelle der Messdaten, jeden Tag einmal rechnen

## Status

Angenommen (06.12.2026, Entscheide des Betreibers). Gebaut in 0.6.60.

Verhältnis zu anderen ADRs:

* **ADR-0008, ADR-0012 Punkt 4:** gelten. Die Lieferungen in `metering.db` bleiben die massgebliche
  Grundlage. Die Tagestabelle ist daraus abgeleitet und jederzeit neu aufbaubar.
* **ADR-0032:** Die Startseite liest die Vollständigkeit des Abschlussmonats aus der Tagestabelle und
  rechnet nie selbst aus den Lieferungen. Die Energiekarte folgt in einem eigenen Schritt.
* Das ältere Konzept `docs/development/Auswertung_EBL-Messdaten_Konzept.md` nennt für die Tagestabelle
  noch «ADR-0010». Diese Nummer gehört inzwischen der Rohdatensicherung. Gemeint ist dieser ADR.

## Kontext

* Bisher rechnete jeder Aufruf von «Summen & Auswertung» und des Monatsabschlusses auf der Startseite
  alles neu aus den Lieferungen: auspacken, gültige Werte wählen, jede Viertelstunde prüfen, summieren.
  Kam ein neuer Tag dazu, wurden alle alten Tage wieder durchgerechnet.
* Gemessen mit einer synthetischen LEG von 1000 Teilnehmern: ein Monat rund 1 bis 2 Minuten, die
  Startseite rund eine Minute. Der Betreiber (05.12.2026): Es soll nur gerechnet werden, was neu ist.
* Am Code geprüft (06.12.2026): Wirksame Werte ändern sich nur, wenn eine Lieferung gespeichert wird
  (`store_document`, auch ein Storno ist eine neue Lieferung). Mitgliedschaften und die Gültigkeit der
  Messpunkte sind ganze Tage und liegen in `shareomat.db`.

## Entscheidung

1. **Tabelle `sdat_day_values` in `metering.db`**, eine Zeile je CommunityID, Messpunkt, lokalem Tag und
   Richtung: Summen Total, LEG und Netz, Anzahl vorläufiger und Ersatzwerte, die verwendeten Lieferungen
   und je Viertelstunde vier Merker (alle drei Werte da, irgendein Wert da, Abweichung über 0.001 kWh,
   Abweichung nur im Rundungsbereich).
2. **Ganze Wh, nie gerundet** (Entscheid des Betreibers, Variante A). Der Importer lehnt Werte mit mehr
   als 3 Nachkommastellen ab, also ist das verlustfrei. Ist ein gespeicherter Wert trotzdem nicht ganz,
   wird der Tag nicht gespeichert, und die Auswertung rechnet diesen Zeitraum aus den Lieferungen.
3. **Gerechnet wird beim Eintreffen.** Ein Datenbank-Trigger merkt beim Speichern einer Lieferung in
   derselben Transaktion, welche Messpunkte und Tage neu zu bilden sind. Ein Hintergrund-Thread baut
   sie gleich nach dem Import und sonst einmal pro Minute:
   * immer den ganzen Tag aus **allen** Lieferungen, mit `load_official_values()`, nie durch Addieren;
   * Monat für Monat, je 100 Messpunkte auf einmal (ein Aufruf je Block, nicht je Tag);
   * erledigt wird nur, was beim Start des Durchgangs offen war; was währenddessen eintrifft, bleibt
     offen.
4. **Lesen:** `period_sums()` summiert die Tageszeilen und wendet dieselben Regeln an (Vollständigkeit
   bis zum letzten Lieferstand, Richtungen des gewählten Zeitraums, Mitgliedschaft je Tag). Ist für den
   Zeitraum noch etwas offen, rechnet «Summen & Auswertung» wie bisher aus den Lieferungen. Die
   Startseite tut das nie; sie zeigt «Messdaten werden verarbeitet». Alte und neue Zahlen werden nie
   gemischt.
5. **Regelversion:** Jede Zeile trägt sie. Ändert ein späteres Update die Regel, wird alles neu aus den
   Lieferungen gebaut. Nach dem Update auf 0.6.60 baut der Thread einmal alle vorhandenen Lieferungen
   auf.
6. **Nicht umgestellt:** die Abrechnung, der Datenexport, die Viertelstunden eines Messpunkts
   («Messwerte») und die Herkunft einer Viertelstunde. Die Abrechnung bleibt beim bisherigen Weg, bis
   die Gleichwertigkeit für sie eigens nachgewiesen und entschieden ist.
7. **Nur den gefragten Teil auspacken:** `load_official_values()` packt ohne Cache nur noch die
   Viertelstunden des gefragten Zeitraums aus, nicht die ganze Monatslieferung. Das Ergebnis ist
   gleich (Vergleichstest). Die Abrechnung nutzt weiter ihren Cache und packt jede Reihe einmal ganz
   aus.
8. Die Tabellen kommen ohne neue Schemanummer dazu (`CREATE … IF NOT EXISTS`). Ein älteres Shareomat
   arbeitet mit der Datei weiter, und der Trigger merkt sich auch dann neue Lieferungen.

## Nachweis

* Der bisherige Weg bleibt unverändert als `_period_sums_from_deliveries()`. Tests vergleichen jedes Feld
  des Ergebnisses für synthetische Fälle: Monats-, Korrektur-, vorläufige und Storno-Lieferung, Lücke,
  neue Richtung mitten im Monat, Abweichung und Rundung in derselben Viertelstunde, Winterzeit,
  Lieferstand mitten am Tag, Beitritt mitten im Zeitraum, Monatszeilen, einzelne Messpunkte.
* Absichtlich eingebaute Fehler im neuen Weg werden von diesen Tests gefunden (Mutationsprüfung).

## Konsequenzen

* Gemessen mit der synthetischen LEG (1000 Teilnehmer, 1100 Messpunkte, 13 Monate Lieferungen), nur auf
  dem Entwicklungsrechner, dessen Zeiten von Lauf zu Lauf schwanken:

  | | ohne Tagestabelle | mit Tagestabelle |
  |---|---|---|
  | erster Aufbau (einmalig nach dem Update) | – | 886 s, 513 500 Zeilen |
  | `metering.db` | 1065 MB | 1190 MB |
  | Summen 1 Tag | 2,5 s | 0,3 s |
  | Summen Monat | 53 s | 0,9 s |
  | Summen Jahr | – | 8,8 s |
  | Startseite mit Abschlussmonat | rund 52 s | 1,4 s |

  Tag und Monat sind Feld für Feld gleich wie der bisherige Weg (gleicher Prüfwert wie vor dem Umbau).
* Nach einer grossen Lieferung oder dem ersten Aufbau dauert es eine Weile, bis die Startseite wieder
  Lücken zeigt. Bei einer kleinen LEG sind das Sekunden (Assumption: hochgerechnet aus der Messung, bei
  einer kleinen LEG nicht eigens gemessen).
* Assumption: Bei mehreren LEGs in einer Installation baut der Thread die Tage aller CommunityIDs;
  gelesen wird je LEG mit ihrer CommunityID.

## Betroffene Dateien

* `shareomat/database/sdat_day_values.py` (neu), `shareomat/database/metering.py`,
  `shareomat/database/sdat_store.py`, `shareomat/database/sdat_analysis.py`,
  `shareomat/database/start_overview.py`, `shareomat/core/collector/sdat_import.py`, `main.py`
* Tests: `tests/test_sdat_day_values.py`, `tests/test_sdat_partial_decode.py`, `tests/test_start_overview.py`
