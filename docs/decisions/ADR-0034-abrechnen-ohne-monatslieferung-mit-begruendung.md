# ADR-0034: Abrechnen ohne Monatslieferung, Freigabe mit Begründung

## Status

Angenommen (13.12.2026, Entscheid des Betreibers). Gebaut in 0.6.61. Teilweise ersetzt durch ADR-0040 (0.6.67).

Verhältnis zu anderen ADRs:

* **ADR-0008, ADR-0012 Punkt 4:** gelten. Abgerechnet wird weiterhin nur mit offiziellen SDAT-Daten.
* **ADR-0013:** gleiches Muster. Fehlende Viertelstunden lassen sich mit Begründung freigeben, jetzt auch eine
  fehlende Monatslieferung.
* **ADR-0032:** Die Startseite wartet nach dem erwarteten Termin nicht mehr auf die Monatslieferung.
* Ersetzt die harte Sperre «keine Monatslieferung» aus 0.6.22 (beschrieben in `docs/sdat_leg_import.md`,
  Abschnitt «Abrechnung ab 0.6.22»).

## Kontext

* Nach VSE SDAT-CH, Messdatenaustauschprozesse, Abschnitt 1.12 (Tabelle «Sequenzbeschreibung Lastgänge /
  Einspeisegänge an LEG-Vertreter»), schickt der Netzbetreiber die E66-Werte nicht plausibilisiert «für
  Informationszwecke» täglich (jeweils die vergangenen 5 Tage) und plausibilisiert spätestens bis Ende des
  5. Arbeitstags nach dem Liefermonat. Wie die plausibilisierte Lieferung aussieht (eine Nachricht für den
  Monat, Teile), steht dort nicht.
* Shareomat erkennt die Monatslieferung seit 0.6.22 an einer E66-Lieferung, deren Berichtszeitraum den ganzen
  Monat abdeckt. Ohne sie sperrte die Freigabe hart.
* November 2026, die erste echte Abrechnung: EBL schickte täglich E66 (ab 07.11.) und am 03.12. eine E31-Lieferung
  für den ganzen November, aber bis 13.12. keine E66-Monatslieferung. Eine Anfrage an EBL vom 08.12. blieb bis
  dahin unbeantwortet.
* Geprüft mit den echten Dateien, nur maskiert gelesen: Der neueste Stand der Tageslieferungen ergibt für den
  07.–30.11. dieselben LEG-Summen wie die E31-Lieferung (an 4 Tagen 0.001 kWh Rundung). Ein Indiz, kein Beweis,
  dass die Tageswerte die endgültigen sind.

## Entscheidung

1. **Fehlt die Monatslieferung, ist das ein Prüfpunkt, keine harte Sperre.** Abgerechnet wird mit dem neuesten
   Stand der Tageslieferungen. Freigegeben wird nur mit schriftlicher Begründung (wie bei ADR-0013), die mit der
   Abrechnung und im Änderungsprotokoll gespeichert wird.
2. **Kommt später eine Lieferung mit anderen Werten**, meldet Shareomat wie bisher, dass eine freigegebene
   Abrechnung abweicht. Die Abrechnung selbst bleibt unverändert (ADR-0001); korrigiert wird mit Storno und neuer
   Abrechnung (ADR-0030).
3. **Gibt es eine Monatslieferung**, gilt alles wie bisher: Ein abgerechneter Wert, der nur in Tageslieferungen
   steht, sperrt hart; weicht eine spätere Tageslieferung ab, braucht es eine Begründung.
4. **Startseite:** Ist der 5. Arbeitstag nach dem Monat vorbei und reichen die Tageslieferungen bis zum
   Monatsende, zeigt der Monatsabschluss «Monatsdaten (fehlen)», «Prüfen» ist der nächste Schritt und der Hinweis
   nennt die fehlende Monatslieferung. Vorher wartet die Startseite wie bisher.
5. **Nicht geändert:** Die Automatik erstellt ohne Monatslieferung weiterhin keinen Entwurf. Ohne Monatslieferung
   wird von Hand gerechnet und freigegeben.
6. **«Tagesdaten» ist erst erledigt, wenn keine Viertelstunde fehlt** (bis 0.6.60 schon, sobald irgendeine
   vollständig war). Lücken werden abgewartet, bis die Monatslieferung da ist oder nicht mehr erwartet wird;
   danach heisst der Schritt «Tagesdaten (Lücken)» und die Tage stehen im Hinweis.
7. **Zustände der Schritte** (Betreiber, 13.12.2026), mit Symbol und Wort: offen (grauer Ring mit Nummer),
   am Laufen (drehende Pfeile, z. B. während die Tagestabelle gebaut wird), fertig, wartet auf dich (▶),
   erledigt (grün gefüllt mit Haken), wartet auf den Netzbetreiber (blauer Ring, nicht gefüllt), fehlt, wird
   nicht mehr abgewartet (gestrichelt mit –). Die Drehung entfällt, wenn der Browser weniger Bewegung wünscht.

## Begründung

* Der Betreiber hat entschieden, den November trotzdem abzurechnen (13.12.2026). Es geht um einen kleinen Betrag,
  und die Daten passen zur E31-Lieferung des Netzbetreibers.
* Die Begründung hält fest, dass bewusst ohne plausibilisierte Monatslieferung abgerechnet wurde. Eine harte
  Sperre hätte nur das Warten auf eine Lieferung erzwungen, die vielleicht nie kommt.
* Verworfen: die Tageslieferungen stillschweigend als endgültig behandeln. Das widerspräche dem VSE-Text, solange
  der Netzbetreiber es nicht bestätigt.

## Konsequenzen

* Jede Abrechnung ohne Monatslieferung braucht eine Begründung, auch in den Folgemonaten, solange der
  Netzbetreiber keine schickt.
* Open question: Antwortet EBL, dass die Tageswerte nach der E31-Lieferung als plausibilisiert gelten, oder kommt
  die Monatslieferung in Teilen, wird die Regel neu beurteilt.

## Betroffene Dateien

* `shareomat/database/billing.py` (`_official_monthly_basis`)
* `shareomat/database/start_overview.py`, `shareomat/web/templates/dashboard.html`,
  `shareomat/web/templates/components/ov_icons.html`, `shareomat/web/static/app.css`
* Tests: `tests/test_billing_review_0622.py`, `tests/test_start_overview.py`

## Überprüfung

Sobald EBL auf die Anfrage vom 08.12.2026 antwortet, oder mit der ersten echten E66-Monatslieferung.

## Nachtrag 16.12.2026: Antwort des Netzbetreibers

Die offene Frage ist beantwortet: Der Monatsversand ist die E31 (3. Arbeitstag). Mit ihrem Erhalt gelten die Daten
des Monats als plausibilisiert. Alle Bestätigungen stehen in `docs/sdat_leg_import.md`, Abschnitt 2.2.

**ADR-0040** (0.6.67) ersetzt darum, was als Monatsversand zählt: die E31 statt einer E66 über den ganzen Monat. Der
Grundsatz bleibt: Fehlt er, lässt sich der Monat mit Begründung freigeben.
