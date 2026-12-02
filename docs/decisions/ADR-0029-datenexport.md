# ADR-0029: Datenexport einer LEG

## Status

Angenommen (02.12.2026). Umsetzung von E7, E16 und Konzept 12.7 (Schritt P13). Gebaut in 0.6.53.

Verhältnis zu anderen ADRs:

* **ADR-0001:** Eine freigegebene Abrechnung wird nie neu gerechnet, auch nicht für den Export.
* **ADR-0008, ADR-0014:** Die Viertelstunden sind gelieferte Werte aus `metering.db`; die
  Ergebnisse je Messpunkt und Tag sind seit Schema 19 eingefroren.
* **ADR-0017:** Rechte und Adressen pro LEG.

## Kontext

* Messwerte, Energiezuordnung und Berechnungen sollen sich unabhängig von Shareomat prüfen lassen.
* Mit dem CSV-Weg sind die alten Berichte weggefallen (0.6.34).

## Entscheidung

1. **Seite «Datenexport»** im Bereich Abrechnung. Wählbar sind Quelle, Teilnehmer, Messpunkte,
   Inhalt und Format. Es geht immer um genau eine LEG, die aktuelle.
2. **Vier Arten:** Ergebnis je Teilnehmer (mit den Preisabschnitten als eigener Datei), je Messpunkt,
   Tageswerte, Viertelstundenwerte.
3. **Freigegebene Abrechnung:**
   * Teilnehmer-, Messpunkt- und Tageswerte kommen aus den eingefrorenen Tabellen.
   * Viertelstunden kommen nur aus den Dateien des Laufs (`billing_sources`). Eine spätere
     Korrekturlieferung erscheint nicht.
   * Die Summen der Viertelstunden müssen die eingefrorenen Tageswerte genau ergeben, und diese die
     Werte je Messpunkt. Sonst gibt es keinen Export, sondern eine Meldung.
   * Viertelstunden, die der Lauf wegen fehlender Werte ausgelassen hat, sind als nicht abgerechnet
     gekennzeichnet. Welche das sind, folgt aus derselben Regel wie bei der Abrechnung, mit der
     heutigen Rolle des Messpunkts. Hat sich die Rolle geändert, merkt es die Summenprüfung.
   * Läufe aus der Zeit vor Schema 19 haben keine eingefrorenen Tageswerte. Für sie gibt es nur die
     Ergebnisse je Teilnehmer und Messpunkt.
   * Ein freigegebener und danach stornierter Lauf lässt sich exportieren und ist als storniert
     gekennzeichnet. Ein Entwurf nicht.
4. **Freier Zeitraum** (höchstens 366 Tage): heutiger Datenstand. «Nicht freigegeben» steht im
   Dateinamen, in jeder Zeile und im Inhaltsverzeichnis. Kommen während des Exports neue Messdaten
   an, wird er abgebrochen.
5. **Auswahl von Teilnehmern:** Wechselte ein Messpunkt innerhalb eines Laufs den Teilnehmer, gibt es
   Tages- und Viertelstundenwerte nur ohne Teilnehmerauswahl. Die eingefrorenen Tage kennen keinen
   Teilnehmer; sonst kämen Tage der anderen Person mit. Beim freien Zeitraum gilt die Zuordnung des
   Tages.
6. **Format (E16):** echte Excel-Datei (`.xlsx`, Kennungen als Text) oder CSV technisch (UTF-8, Komma,
   Dezimalpunkt, ISO 8601). Excel höchstens 1'048'575 Zeilen je Datei, darüber ein Hinweis auf CSV.
   * Das Ergebnis ist **immer** eine ZIP mit `manifest.json`, auch bei nur einer Datei. Das Konzept
     verlangte sie nur bei mehreren; so fehlen Stand, Auswahl und Prüfsummen nie.
   * Das Manifest enthält LEG, Zeitraum, Auswahl, Lauf und Fingerabdruck, Datenstand,
     Programmversion und SHA-256 je Datei.
7. **Recht `data.export`** («Daten exportieren») pro LEG, auch für das Ansehen der Seite und das
   Herunterladen. Es haben der Installations-Admin und die Rolle LEG-Verwaltung. Die Rollen
   Abrechnung und Nur lesen haben es nicht; für sie fehlt der Menüpunkt.
8. **Sicherheit:**
   * Passwort erneut, wenn die letzte Eingabe länger als 10 Minuten zurückliegt.
   * Anforderung, Ergebnis, Herunterladen und Löschen stehen im Änderungsprotokoll.
   * Formel-Schutz: Texte, die mit `=`, `+`, `-`, `@`, Tabulator oder Zeilenumbruch beginnen,
     bekommen ein Hochkomma. Zahlen behalten ihr Vorzeichen.
   * Die Datei liegt in einem eigenen Ordner neben der Datenbank (HA: `/data/exports`), nicht unter
     `/config` oder `/share`. Abholen kann sie nur, wer sie angefordert hat, und nur in dieser LEG.
     Sie wird nach einer Stunde, auf Wunsch und bei jedem Start gelöscht.
   * Keine Adressen, E-Mails, Bankdaten oder Zugangsdaten im Export.
9. **Mengen:** Der Export läuft im Hintergrund und wird gestreamt. Viertelstunden werden je Monat und
   25 Messpunkte gelesen. Es läuft einer gleichzeitig; der Fortschritt steht auf der Seite.
   * Gemessen auf dem Entwicklungsrechner, 1000 künstliche Teilnehmer, Tages- und Viertelstundenwerte,
     CSV: 1 Monat (3,7 Mio. Zeilen) 119 s, Spitze 356 MB Arbeitsspeicher; 3 Monate (11,5 Mio. Zeilen)
     364 s, Spitze 366 MB. Der Speicher wächst also nicht mit dem Zeitraum.
   * Ein ganzes Jahr und der HA-Host sind nicht gemessen.
10. **`openpyxl`** ist wieder eine Abhängigkeit (nur zum Schreiben). Das Konzept nahm an, sie sei es
    noch; sie war mit dem CSV-Weg entfernt worden.

## Nicht Teil dieser Entscheidung

* Das Recht einer Rolle einzeln zuteilen (feinere Rechte, später).
* Ergebnisse je Teilnehmer eines freien Zeitraums rechnen die Vorschau; sie hält den Zeitraum im
  Speicher (ADR-0028).

## Konsequenzen

* Freigegebene Abrechnungen lassen sich mit fremden Werkzeugen nachrechnen.
* Wer eine Exportdatei herunterlädt, ist für deren Aufbewahrung verantwortlich.
* Needs verification: Dateirechte des Exportordners auf Linux; die Tests laufen auf Windows.

## Betroffene Dateien

* `shareomat/core/export/` (`data`, `writers`, `job`), `shareomat/web/pages/data_export.py`,
  `shareomat/web/templates/data_export/view.html`
* `shareomat/security/permissions.py`, `shareomat/web/server.py`, `shareomat/web/navigation.py`,
  `shareomat/web/rendering.py`, `main.py`, `requirements.txt`, `ha_addon/requirements.txt`
* Tests: `tests/test_data_export_p13.py`
