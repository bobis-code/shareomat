# ADR-0040: Die E31 bestätigt den Monat; verglichen werden Werte, nicht Dateien

## Status

Angenommen (16.12.2026, Entscheid des Betreibers). Gebaut in 0.6.67.

Verhältnis zu anderen ADRs:

* **ADR-0034:** Der Grundsatz gilt weiter (Abrechnen ohne Monatsversand, Freigabe mit Begründung). Was als
  Monatsversand zählt, ist durch Punkt 1 **ersetzt**.
* **ADR-0037 Punkt 1** (Rundung bis 0.001 kWh pro Tag): **ersetzt** durch Punkt 3.
* **ADR-0035:** Der Vergleich nennt weiterhin die Tage. Die Regel «ändert sich etwas, neu berechnen» ist durch
  Punkt 4 genauer gefasst.
* **ADR-0031:** Punkt 5 ersetzt, worauf der Schritt «Abrechnung erstellen» wartet. Alles andere gilt.
* **ADR-0032 Punkte 4 und 5:** Der Termin ist ersetzt (Punkt 6), der Monat des Abschlusses ergänzt (Punkt 7).
* **ADR-0001, ADR-0013, ADR-0030:** gelten unverändert.

## Kontext

* Der Netzbetreiber hat den Ablauf schriftlich bestätigt (`docs/sdat_leg_import.md`, Abschnitt 2.2): Der
  Monatsversand ist die **E31**, am 3. Arbeitstag. Mit ihrem Erhalt gelten die Daten des Monats als plausibilisiert.
  Weicht die Summe der E66 ab, fehlen korrigierte E66.
* Shareomat suchte bisher eine E66 über den ganzen Monat. Die kommt nicht. Jeder Monat hätte eine Begründung
  gebraucht, und die Automatik hätte nie einen Entwurf angelegt.
* Betreiber, 16.12.2026: «prüfe zuerst unseren Ablauf, damit wir sicher sind, nichts zu verpassen». Dabei zeigten
  sich weitere Stellen, an denen ein richtiger Monat hängen geblieben wäre:
  * Die täglichen E66 enthalten die letzten 5 Tage, also nach der E31 nochmals die letzten Tage des Vormonats. Schon
    eine neue Datei mit **gleichen** Werten galt als Änderung: falscher Hinweis «Korrekturabrechnung prüfen», keine
    automatischen Belege, Freigabe eines Entwurfs verweigert.
  * Eine korrigierte E66 über den ganzen Monat für **einen** Messpunkt galt als Monatslieferung. Alle anderen
    Messpunkte waren dann hart gesperrt, auch mit Begründung.
  * Im November 2026 wichen einzelne Viertelstunden um 0.001 kWh ab, je Fluss fünf im Monat. Fallen zwei auf
    denselben Tag, wäre eine Begründung nötig gewesen. Mit mehr Messpunkten geschieht das öfter.
  * Solange ein älterer Monat auf Zahlungen wartete, zeigte die Startseite den nächsten Monat nicht. Umgekehrt
    verschwanden offene Punkte des älteren Monats, sobald der nächste abgerechnet war.

## Entscheidung

1. **Bestätigung:** Ein Kalendermonat ist bestätigt, wenn eine E31 vorliegt, deren Berichtszeitraum den ganzen Monat
   abdeckt. Fehlt sie, ist das **ein** Prüfpunkt mit Begründung («Monatsversand (E31) fehlt»); die fehlende
   Kontrolle wird nicht zusätzlich gemeldet. Eine E66 über den ganzen Monat bestätigt nichts mehr und sperrt nichts.
2. **Kontrolle:** Ob ein bestätigter Monat stimmt, entscheidet der Vergleich mit der E31: Tage ohne E66, Tage ohne
   E31-Werte und abweichende Tage sind Prüfpunkte. Der Text sagt, was zu tun ist: beim Netzbetreiber melden.
3. **Rundung je Viertelstunde:** Der Netzbetreiber rundet jeden Wert einzeln auf 0.001 kWh. Die Summe von n Werten
   kann deshalb um höchstens (n + 1) × 0.0005 kWh von der E31 abweichen. Innerhalb dieser Grenze ist es ein Hinweis,
   darüber ist der Tag ein Prüfpunkt. Bei zwei Messpunkten sind das 0.001 kWh, bei drei 0.002 kWh. Abweichungen mit
   verschiedenem Vorzeichen heben sich nicht auf. Abgerechnet werden immer die E66.
4. **Werte statt Dateien:** Eine freigegebene Abrechnung gilt nur dann als abweichend, wenn sich Mengen (je
   Teilnehmer, Messpunkt und Tag), Preise oder Beträge ändern, oder wenn ein Prüfpunkt dazukommt, den es bei der
   Freigabe nicht gab. Verglichen wird die Ursache, nicht der Wortlaut; bei einer E31-Abweichung auch die Tage. Ein
   Entwurf lässt sich freigeben, solange Werte und Prüfpunkte genau gleich sind.
5. **Automatik:** Sie legt einen Entwurf an, wenn der Monat bestätigt ist, die E66 vollständig sind und die Summen
   stimmen. Sonst wartet sie und sagt, was beim Netzbetreiber zu melden ist. Von Hand geht es mit Begründung.
6. **Termine:** Erwartet wird die E31 um den 3. Arbeitstag. Danach steht auf der Startseite, dass sich der Versand
   verzögert. Nach dem 5. Arbeitstag (spätester Termin nach VSE) wird nicht mehr gewartet, der Monat lässt sich mit
   Begründung abrechnen.
7. **Kein Monat verdeckt einen anderen:** Die Startseite nennt den letzten Kalendermonat auch dann, wenn ein älterer
   noch offen ist, und offene Schritte älterer Abrechnungen auch dann, wenn der neuere schon abgerechnet ist.

## Begründung

* Ohne E31 brauchte es schon bisher immer eine Begründung. Die E66-Monatsregel hat nichts zusätzlich gesichert.
* Eine Datei mit gleichen Werten ändert keine Rechnung. Ein Hinweis, der jeden Monat kommt, wird übersehen.
* Die Rundungsgrenze ist dieselbe Rechnung wie beim Energie-Clearing (`_official_clearing`).

## Konsequenzen

* Ein Entwurf von vor 0.6.67 mit offenen Prüfpunkten muss neu berechnet werden, weil sich ihre Texte geändert haben.
* Kommt die E31 zwischen Entwurf und Freigabe, muss der Entwurf neu berechnet werden. Er braucht danach keine
  Begründung mehr.
* Die gespeicherte Abrechnung nennt die Dateien, aus denen sie berechnet wurde, auch wenn inzwischen neuere mit
  gleichen Werten da sind.
* Aufsummiert kann die erlaubte Rundung an einem Tag mehr als 0.001 kWh ergeben. Der Hinweis nennt die Summe.
* Andere Netzbetreiber, die keine E31 schicken, brauchen weiterhin jeden Monat eine Begründung.

**Assumption:** Der Netzbetreiber rundet kaufmännisch auf 0.001 kWh und bildet die E31 aus genaueren Werten. Das passt
zu den Daten vom November 2026, ist aber nicht bestätigt.

**Needs verification:** Beginnt eine LEG mitten im Monat, ist offen, ob die E31 trotzdem den ganzen Monat als
Zeitraum nennt. Wenn nicht, verlangt dieser erste Monat eine Begründung.

## Betroffene Dateien

* `shareomat/database/billing.py` (`month_confirmed`, `_e31_crosscheck`, `_same_values`, `_new_findings`,
  `_differs_from_released`, `_draft_outdated`; `_official_monthly_basis` entfällt)
* `shareomat/database/billing_review.py`, `shareomat/database/sdat_store.py` (`covering_documents`)
* `shareomat/database/start_overview.py`, `shareomat/automation_job.py`
* Texte: `web/pages/automation.py`, `templates/dashboard.html`, `templates/analysis/sums.html`
* Tests: `tests/test_month_process_0667.py` (November bis März durchgespielt), `tests/test_start_overview.py`,
  `tests/test_billing_review_0622.py`
