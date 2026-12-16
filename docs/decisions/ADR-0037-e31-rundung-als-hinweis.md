# ADR-0037: E31-Abweichung bis 0.001 kWh pro Tag ist Rundung (Hinweis)

## Status

Angenommen (13.12.2026, Entscheid des Betreibers). Gebaut in 0.6.64. Punkt 1 ersetzt durch ADR-0040 (0.6.67):
geprüft wird je Viertelstunde statt pro Tag.

Verhältnis zu anderen ADRs:

* **ADR-0035 Punkt 3** («Weiterhin exakt, ohne Rundungstoleranz»): für Abweichungen bis 0.001 kWh pro Tag und
  Fluss ersetzt durch diesen ADR. Der Vergleich pro Tag und die übrigen Teile der E31-Kontrolle gelten.
* **ADR-0036:** gilt. Der neue Hinweis erscheint in der Zeile «Rundung des Netzbetreibers»; dazu kommen Beispiele
  im leeren Begründungsfeld und kürzere Texte in der Zeile «Fehlende Messdaten» (siehe Entscheidung 2 und 3).

## Kontext

Bei der Freigabe des Novembers 2026 verlangte die Zeile «E31-/E66-Abweichungen» eine Begründung für 4 Tage mit je
0.001 kWh Abweichung zwischen der Summe der Einzelwerte (E66) und den LEG-Summen (E31) des Netzbetreibers. Beide
Zahlen kommen vom Netzbetreiber; 0.001 kWh ist die kleinste Einheit der SDAT-Daten. Dieselbe Art Rundung ist
für «Total ≠ LEG + Rest» je Messpunkt und für das Energie-Clearing seit 0.6.18 ein Hinweis.

Betreiber: «sonst weiss der User ja gar nicht, was dort überhaupt hinein soll, und 0.001 sind ja normal, käme
einfach immer, das bringt nichts.»

Needs verification: Wie der Netzbetreiber die E31-Summen bildet (aus ungerundeten Werten oder aus den E66), ist
nicht bestätigt (Anfrage an EBL vom 08.12.2026 offen). Dass es Rundung ist, folgt aus der Grösse der Abweichung.

## Entscheidung

1. **Toleranz:** Weicht an einem Tag mit E66 und E31 die Summe in jedem Fluss (Richtung und Energieart) um
   höchstens 0.001 kWh ab, ist das ein Hinweis «… um höchstens 0.001 kWh … (Rundung des Netzbetreibers,
   abgerechnet werden die E66-Werte)». Ab 0.002 kWh in einem Fluss bleibt der Tag ein Prüfpunkt mit Begründung,
   wie bisher. Tage mit E31 ohne E66 und mit E66 ohne E31 bleiben unverändert Prüfpunkte.
2. **Beispiele im Begründungsfeld:** Jede Zeile, die eine Begründung braucht, zeigt im leeren Feld ein Beispiel,
   was hinein gehört (z. B. «Keine Monatslieferung erhalten; Anfrage beim Netzbetreiber vom … noch
   unbeantwortet»). Das Beispiel wird nicht gespeichert.
3. **«Fehlende Messdaten» ohne Wiederholung:** Zeitraum, was fehlt und die Menge stehen je einmal da. Deckt die
   E31 die ganze Lücke ab, heisst es nur «Menge: X kWh LEG-Energie (laut E31)».

## Begründung

* Eine Begründung für etwas, das jeden Monat kommt und nichts bedeutet, wird zur Floskel und verdeckt echte
  Abweichungen.
* Die Grenze ist dieselbe wie bei den bestehenden Rundungs-Hinweisen (`_SDAT_RESOLUTION_KWH`).

## Konsequenzen

* Fallen an einem Tag zwei Rundungen in dieselbe Richtung (0.002 kWh), bleibt der Tag ein Prüfpunkt. Im
  November 2026 kam das nicht vor (grösste Abweichung 0.001 kWh).
* Die Freigabe rechnet neu und vergleicht die Prüfpunkte (ADR-0035). Ein Entwurf mit der alten Meldung lässt
  sich deshalb nach dem Update nicht mehr freigeben: verwerfen, löschen, neu berechnen.
* Die Automatik (ADR-0031) zählt einen Prüfpunkt weniger; sie gibt weiterhin nichts selbst frei.

## Betroffene Dateien

* `shareomat/database/billing.py` (`_e31_crosscheck`)
* `shareomat/database/billing_review.py`, `shareomat/web/templates/billing/_parts.html`
* Tests: `tests/test_billing_review_table_0663.py`, `tests/test_billing_release_points_0662.py`
