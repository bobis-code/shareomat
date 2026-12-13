# ADR-0035: Prüfpunkte mit Tagen, Freigabe Punkt für Punkt, verworfene Entwürfe löschen

## Status

Angenommen (13.12.2026, Entscheid des Betreibers). Gebaut in 0.6.62.

Punkt 4 (Häkchen und Begründung je Prüfpunkt) ist ersetzt durch ADR-0036 (Prüfung und Freigabe als Tabelle,
0.6.63). Die übrigen Punkte gelten.

Punkt 3: Abweichungen bis 0.001 kWh pro Tag und Fluss sind seit 0.6.64 ein Hinweis (Rundung), siehe ADR-0037.

Verhältnis zu anderen ADRs:

* **ADR-0001:** gilt. Eine Abrechnung, die je freigegeben war, wird nie geändert und nie gelöscht.
* **ADR-0013, ADR-0034:** gelten. Weiche Prüfpunkte lassen sich weiterhin nur mit schriftlicher Begründung
  freigeben, jetzt mit einer Begründung je Punkt.
* **ADR-0031 (Automatik):** Ein Monat, dessen Entwurf verworfen wurde, blieb bisher Sache des Betreibers. Wird der
  verworfene Entwurf gelöscht, gilt der Monat wieder als offen (siehe Konsequenzen).

## Kontext

Bei der ersten echten Abrechnung (November 2026) zeigte die Freigabeseite (Betreiber, 13.12.2026: «sieht man ja
gar nicht was den fehlt und gezielt freigeben kann man auch nicht»):

* «576 von 2880 Viertelstunden ohne Messwert»: nur eine Anzahl, nicht welche Tage.
* Sechs Zeilen «E31-Kontrolle …: Summe E66 … ≠ E31 …» über den ganzen Monat. Dass die Differenz fast ganz aus den
  Tagen ohne E66-Lieferung kam, war nicht zu sehen.
* «Nicht abgerechnet: … (zusammen 0.000 kWh LEG-Energie)», obwohl die Menge unbekannt war, nicht null.
* Ein einziges Begründungsfeld für alle Prüfpunkte.
* Verworfene Entwürfe blieben als «Storniert» für immer in der Liste (Betreiber: «da füllst du ja nur Datenberge
  auf, für Entwürfe, die keinen interessieren»).

## Entscheidung

1. **Fehlende Viertelstunden nennen die Tage:** ganze Tage als Bereich («ganze Tage 01.11.–06.11.»), angebrochene
   Tage mit der Anzahl fehlender Viertelstunden («teilweise 08.11. (4)», höchstens 10 Tage aufgezählt). Gilt für
   die Meldung je Messpunkt und für «Nicht abgerechnet».
2. **Unbekannt statt 0:** Hat der Netzbetreiber für die nicht abgerechneten Viertelstunden keinen Wert geliefert,
   heisst es «LEG-Energie unbekannt», bei teilweise bekannten «mindestens … kWh, für N Viertelstunde(n)
   unbekannt».
3. **E31-Kontrolle pro Tag** (bleibt ein Hinweis, sperrt nie hart): Tage mit E31, aber ohne E66 (mit der
   LEG-Energie laut E31, die nicht abgerechnet wird); Tage mit E66, aber ohne E31 (keine Kontrolle möglich); Tage
   mit beiden, deren Summen abweichen (Tag, grösste Abweichung, betroffene Flüsse). Stimmen die Tage mit beiden
   überein, gibt es dafür keinen Prüfpunkt. Weiterhin exakt, ohne Rundungstoleranz.
4. **Freigabe Punkt für Punkt:** Jeder weiche Prüfpunkt hat ein Häkchen «geprüft» und ein eigenes
   Begründungsfeld. Freigegeben wird erst, wenn alle abgehakt und begründet sind. Gespeichert wird im bisherigen
   Feld (`release_override_reason`), Punkt für Punkt mit Nummer, Text und Begründung; keine Änderung der Datenbank.
   Ältere Freigaben mit einem Satz für alles werden wie bisher mit der Liste der Punkte angezeigt.
5. **Verworfene Entwürfe:** Ein Entwurf, der nie freigegeben war und verworfen wurde, heisst «Verworfen» (nicht
   mehr «Storniert») und lässt sich löschen, mit allem, was für ihn gespeichert wurde (Zeilen, Messpunkte,
   Tageswerte, Quellen, Preise). Das Änderungsprotokoll behält einen Eintrag. Eine Abrechnung, die je freigegeben
   war, bleibt, auch storniert.

## Begründung

* Wer freigibt, muss sehen, was fehlt und warum E31 abweicht, sonst ist die Begründung geraten.
* Eine Begründung je Punkt macht später nachvollziehbar, was bei der Freigabe bewusst hingenommen wurde.
* Ein verworfener Entwurf war nie Grundlage eines Belegs. Ihn aufzubewahren bringt keine Nachvollziehbarkeit, nur
  eine längere Liste.
* Verworfen: verworfene Entwürfe nur ausblenden. Der Betreiber will sie nicht aufbewahren.

## Konsequenzen

* Die Texte der Prüfpunkte ändern sich. Ein Entwurf, der vor 0.6.62 gespeichert wurde, lässt sich deshalb nicht
  mehr freigeben (die Freigabe rechnet neu und vergleicht auch die Prüfpunkte): verwerfen und neu berechnen.
* Ist der einzige Entwurf eines Monats gelöscht, gilt der Monat für die Automatik wieder als offen. Ist ihr
  Schritt «Abrechnung» eingeschaltet, kann sie wieder einen Entwurf anlegen, sobald die Monatslieferung da ist
  (ohne Monatslieferung legt sie nach ADR-0034 Punkt 5 keinen an).
* Die Nummer (`id`) eines gelöschten Entwurfs kann SQLite später wieder vergeben. Das Änderungsprotokoll nennt
  deshalb beim Löschen Zeitraum und Version.

## Betroffene Dateien

* `shareomat/database/billing.py` (Meldungen, `_e31_crosscheck`, `delete_discarded_draft`)
* `shareomat/web/pages/billing.py`, `shareomat/web/templates/billing/detail.html`,
  `shareomat/web/templates/billing/list.html`, `shareomat/web/templates/invoices/issue_preview.html`
* Tests: `tests/test_billing_release_points_0662.py`, `tests/test_sdat_import_and_billing.py`,
  `tests/test_migration19.py`
