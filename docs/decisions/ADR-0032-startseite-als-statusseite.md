# ADR-0032: Startseite als Statusseite, LEG-Auswahl immer sichtbar

## Status

Angenommen (05.12.2026, Entscheide des Betreibers). Gebaut in 0.6.59.

Verhältnis zu anderen ADRs:

* **ADR-0017 Punkt 3** («LEG-Auswahl oben, sobald es mehr als eine LEG gibt»): **ersetzt durch Punkt 6
  dieses ADR.** Die Auswahl erscheint auch mit einer LEG. Alles andere aus ADR-0017 gilt, auch die
  Adressen: mit einer LEG ohne `/leg/<key>`.
* **ADR-0001, ADR-0013, ADR-0030:** gelten. Die Startseite rechnet nichts selbst, sie liest dieselben
  Funktionen wie die übrigen Seiten.

## Kontext

* Die bisherige Startseite zeigte den Dienststatus, Zähler für Teilnehmer, Messpunkte und Tarif,
  «Noch keine Abrechnung berechnet» doppelt und zwei Schnellzugriffe. Was offen ist (z. B. fehlende
  Zustimmungen zu einer neuen Vertragsversion), stand nur auf den einzelnen Seiten.
* Wunsch des Betreibers (05.12.2026): eine **Statusseite**. Alles Wichtige direkt dort, vor allem was
  offen ist, zusammengefasst und mit dem Weg zur Stelle, wo man es erledigt.
* Mit nur einer LEG sah man oben nicht, in welcher LEG man arbeitet.

## Entscheidung

1. **Reihenfolge von oben nach unten** (Entwurf 4, vom Betreiber gewählt):
   1. Zusammenfassung: ein Satz als Urteil und drei Zähler «Für dich zu tun», «Wartet auf andere»,
      «System».
   2. «Deine nächsten Schritte», je mit Knopf zur Stelle. Fällt weg, wenn nichts zu tun ist.
   3. Vier Bereiche: Messdaten, Teilnehmer & Vertrag, Abrechnung, Zahlungen.
   4. Monatsabschluss in sieben Schritten (Tagesdaten, Monatsdaten, Prüfen, Belege freigeben, Versand,
      Zahlungen, Auszahlung), auf dem Handy als Liste.
   5. «Wartet auf andere» und «Termine» nebeneinander.
   6. System als eine Zeile zum Aufklappen. Eine Störung erscheint zusätzlich oben als Aufgabe.
2. **Nichts wird ein zweites Mal gerechnet.** Jede Aussage kommt aus einer Funktion, die schon eine
   andere Seite benutzt: Checkliste (`build_checklist`), Monatsabschluss (`month_overview`),
   Monatslieferung (`covering_documents`), Vollständigkeit (`period_sums`), Datenstand (`data_until`),
   Swisseldex, Sicherung, Automatik. Die Startseite schreibt nichts.
3. **Zustandswörter sagen nur, was stimmt.** «Noch nichts versendet» ist grau, nicht «nichts offen»
   grün. «Daten bis 05.12.» heisst nicht «vollständig». Farbe steht nie allein, immer mit Wort und
   Symbol. Leere Teile fallen weg, statt etwas zu erfinden.
4. **Monat des Abschlusses:** der letzte Abrechnungslauf, ausser er ist älter als der letzte
   Kalendermonat und schon abgeschlossen. Sonst der letzte Kalendermonat, noch ohne Lauf.
5. **Erwartete Monatslieferung:** um den 5. Arbeitstag des Folgemonats (VSE SDAT-CH Prozess 1.12, wie
   in der Abrechnung). Feiertage werden nicht gezählt, deshalb steht dort «ungefähr».
6. **LEG-Auswahl oben immer sichtbar**, auch mit einer LEG: «LEG aktiv: <Name>» mit Auswahl. Sie zeigt
   nur die LEGs, die der Benutzer öffnen darf. «Alle LEGs verwalten» sieht nur der
   Installations-Admin.
7. **Ein Knopf erscheint nur, wenn der Benutzer die Zielseite öffnen darf.** Fällt ein Teil der
   Startseite aus, zeigt er eine eigene Meldung, und der Rest erscheint trotzdem.

## Nicht Teil dieser Entscheidung

* **Energie der Gemeinschaft** (Einspeisung, Bezug, in der LEG geteilt; Monat, Jahr, Gesamt).
  Entscheid des Betreibers (05.12.2026): Sie kommt erst, wenn die Tageswerte gespeichert sind. Über
  `period_sums` rechnet sie bei jedem Aufruf alles neu aus den Lieferungen. Gemessen mit einer
  synthetischen LEG von 1000 Teilnehmern: ein Monat 52 s, ein Jahr nicht in vernünftiger Zeit.

## Konsequenzen

* Der Monatsabschluss prüft die Vollständigkeit des Monats über `period_sums`. Bei einer kleinen LEG
  ist das schnell. Bei der synthetischen LEG mit 1000 Teilnehmern dauert die Startseite dadurch rund
  52 s. Das wird erst mit den gespeicherten Tageswerten schneller.
* Needs verification: Die Erkennung der Monatslieferung ist eine Annahme, bis die erste echte da ist
  (siehe ADR-0031).

## Betroffene Dateien

* `shareomat/database/start_overview.py`, `shareomat/database/participant_checklist.py`
  (`OpenVersionTask.total`)
* `shareomat/web/pages/dashboard.py`, `shareomat/web/templates/dashboard.html`,
  `shareomat/web/templates/components/ov_icons.html`, `shareomat/web/templates/components/topbar.html`,
  `shareomat/web/rendering.py`, `shareomat/web/static/app.css`
* Tests: `tests/test_start_overview.py`, `tests/test_web_pages_dashboard.py`
