# ADR-0036: Prüfung und Freigabe der Abrechnung als Tabelle

## Status

Angenommen (13.12.2026, Vorgabe des Betreibers). Gebaut in 0.6.63.

Verhältnis zu anderen ADRs:

* **ADR-0035 Punkt 4 (Freigabe Punkt für Punkt mit Häkchen):** ersetzt durch Punkt 2–4 hier. Die übrigen Punkte
  von ADR-0035 gelten.
* **ADR-0001, ADR-0013, ADR-0034:** gelten unverändert. Welche Prüfpunkte hart, weich oder Hinweis sind, welche
  Prüfungen laufen und wann freigegeben werden darf, bleibt in `shareomat/database/billing.py`
  (`release_billing_run` rechnet bei der Freigabe neu und prüft selbst).

## Kontext

Die Vorschau und die Seite einer Abrechnung zeigten nach 0.6.62 alle Prüfpunkte als Textblock untereinander,
die Preise und Teilnehmer als lange Tabellen und die Quelldateien offen (Betreiber, 13.12.2026: «oben die Texte,
so liest das keiner, viel zu wenig klar»; «LEG-Preis … mache da zuerst den Preis, oder mache das Wichtigste
wenigstens fett»).

Vorgabe des Betreibers:

* Klare Hierarchie, Schweregrad mit Farbe (rot sperrt, orange Freigabe mit Begründung, blau nur Hinweis).
* Zusammengehörige Meldungen zusammenfassen, technische Details aufklappbar.
* Vollständigkeit sichtbar (Tage, Prozent, fehlende Tage, Messpunkte), Quelldateien zugeklappt.
* Preise in Rp./kWh als Kacheln, Teilnehmer mit Name, Bezug, Lieferung und Saldo vorne, Messpunkte im Detail.
* Prüfmeldungen als Tabelle: Status, Prüfmeldung (Titel, Beschreibung, Zeitraum, Auswirkung), Begründung mit
  sichtbarem mehrzeiligem Feld, Aktion «Übernehmen». Nach «Übernehmen» ändert sich der Status, die Begründung
  bleibt bis zur Freigabe änderbar. Harte Punkte ohne Übersteuerung, Hinweise ohne Begründung. Unter der Tabelle,
  wie viele Punkte offen sind und ob freigegeben werden kann.
* «Die bestehende Berechnungslogik, Datenvalidierung, Freigabebedingungen, Protokollierung und
  Datenbankstruktur dürfen dadurch nicht verändert werden. Es dürfen keine Prüfungen entfernt, abgeschwächt
  oder unterdrückt werden.» und «Intern bleibt die Protokollierung jeder einzelnen Originalmeldung vollständig
  erhalten.»

## Entscheidung

1. **Gruppen nach Ursache** (`shareomat/database/billing_review.py`): Die weichen Prüfpunkte werden anhand ihres
   Texts einer Zeile zugeordnet: «Fehlende Messdaten» (fehlende Viertelstunden je Messpunkt, «Nicht
   abgerechnet», E31-Tage ohne E66), «Monatslieferung fehlt», «E31-/E66-Abweichungen», «E31-Kontrolle nicht
   möglich» und weitere. Jede Zeile enthält ihre Originalmeldungen (aufklappbar «Technische Meldungen»). Ein
   Prüfpunkt, den die Tabelle nicht kennt, bekommt eine eigene Zeile «Prüfpunkt» mit seinem Text; harte Punkte
   je eine Zeile; Hinweise zu Rundungen eine gemeinsame Zeile. Es fällt nichts weg.
2. **Begründung je Zeile vor der Freigabe:** «Übernehmen» speichert die Begründung der Zeile im
   Änderungsprotokoll (`audit_events`, Aktion `review_reason`, gebunden an den Berechnungszeitpunkt des
   Entwurfs). Jede Änderung ist ein eigener Eintrag; ein leeres Feld nimmt die Begründung zurück. Nur beim
   Entwurf und nur für Zeilen mit weichen Punkten. Keine Änderung der Datenbankstruktur.
3. **Freigabe:** Die Schaltfläche «Abrechnung freigeben» ist aktiv, wenn es keine harten Punkte gibt und jede
   Zeile eine Begründung hat. Gespeichert wird wie seit 0.6.62 im bisherigen Feld `release_override_reason`,
   jede Originalmeldung mit Nummer und der Begründung ihrer Zeile. Weitere Zeilen einer Begründung werden wie die
   Zeile «Begründung:» eingerückt. `release_billing_run` prüft wie bisher selbst.
4. **Anzeige nach der Freigabe:** dieselbe Tabelle, ohne Eingabefelder, mit der Begründung je Zeile. Freigaben
   mit einem Satz für alles (vor 0.6.62) zeigen diesen Satz über der Tabelle.
5. **Seitenaufbau** (Vorschau und Abrechnung): Kopf mit Zeitraum, Status und vier Kennzahlen; Prüfung; Daten­
   vollständigkeit (Tage vollständig, Prozent, Tage mit fehlenden Werten, Messpunkte, Quelldateien zugeklappt);
   LEG-Preise in Rp./kWh; Teilnehmer. Auf dem Smartphone werden die Spalten der Prüftabelle untereinander
   dargestellt.

## Begründung

* Wer freigibt, soll pro Ursache entscheiden, nicht pro Meldungstext. Die Originalmeldungen bleiben trotzdem
  vollständig sichtbar und gespeichert.
* Die Begründungen im Änderungsprotokoll brauchen keine neue Tabelle oder Einstellung. Weil sie an den
  Berechnungszeitpunkt gebunden sind, erbt ein späterer Entwurf mit derselben Nummer (ADR-0035) keine.
* Verworfen: Karten statt Tabelle (vom Betreiber abgelehnt); eine neue Tabelle für Entwurfs-Begründungen
  (Schemaänderung, vom Betreiber ausgeschlossen).

## Konsequenzen

* Die Zuordnung zu Zeilen hängt an den Texten in `billing.py`. Ändert sich ein Text, landet der Punkt in einer
  eigenen Zeile «Prüfpunkt»: er bleibt sichtbar und braucht weiterhin eine Begründung, nur nicht gruppiert.
* Die Beschreibung, Auswirkung und Massnahme einer Zeile sind aus den Meldungen abgeleitet. Bei «Fehlende
  Messdaten» nennt die Auswirkung jede Quelle mit ihren Tagen (E31 nur für die Tage ganz ohne E66).
* Eine getippte, aber nicht übernommene Begründung geht beim Freigeben nicht mit; die Freigabe meldet die
  offenen Zeilen.

## Betroffene Dateien

* `shareomat/database/billing_review.py` (neu)
* `shareomat/web/pages/billing.py`, `shareomat/web/templates/billing/_parts.html` (neu),
  `shareomat/web/templates/billing/preview.html`, `shareomat/web/templates/billing/detail.html`,
  `shareomat/web/static/app.css`
* Tests: `tests/test_billing_review_table_0663.py`, `tests/test_billing_release_points_0662.py`,
  `tests/test_web_pages_billing.py`
