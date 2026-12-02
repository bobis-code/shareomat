# ADR-0030: Ein Tag wird nur einmal verrechnet

## Status

Angenommen (02.12.2026, Entscheid des Betreibers). Gebaut in 0.6.54.

Verhältnis zu anderen ADRs:

* **ADR-0001:** bleibt. Eine freigegebene Abrechnung wird nicht geändert; eine Korrektur ist ein
  neuer Lauf, nachdem der alte storniert ist.
* **ADR-0013:** Diese Sperre ist kein Prüfpunkt und lässt sich mit keiner Begründung übersteuern.

## Kontext

* Bis 0.6.53 prüften weder die Freigabe noch das Erstellen der Belege, ob ein anderer freigegebener
  Lauf dieselben Tage enthält.
* Mit künstlichen Daten liess sich derselbe Monat zweimal und seine erste Hälfte ein drittes Mal
  freigeben und verrechnen. Dieselbe Person bekam drei Rechnungen für dieselbe Energie.

## Entscheidung

1. **Freigabe:** Enthält ein anderer freigegebener Lauf derselben LEG auch nur einen gemeinsamen Tag,
   wird sie verweigert, auch mit Begründung. Geprüft wird unter der Schreibsperre. Von zwei
   gleichzeitigen Freigaben gelingt nur eine.
2. **Belege:** Dieselbe Prüfung gilt beim Erstellen. Läufe, die vor 0.6.54 doppelt freigegeben wurden,
   bekommen keine Belege, bis einer davon storniert ist.
3. **Entwürfe und stornierte Läufe** sperren nicht. Mehrere Entwürfe desselben Monats bleiben
   möglich. Andere LEGs sperren nicht.
4. **Korrekturweg:** Belege stornieren, Abrechnung stornieren, neu berechnen und freigeben. Das war
   schon der vorgesehene Weg.
5. **Sichtbar:** Vorschau und Entwurf sagen es vor dem Klick und nennen die andere Abrechnung.

## Konsequenzen

* Ist für eine Abrechnung schon eine Zahlung gebucht, lassen sich ihre Belege nicht stornieren. Dann
  ist für diese Tage auch keine neue Abrechnung möglich. Korrekturbelege nach einer Zahlung gibt es
  noch nicht (TODO). Vorher war das nur durch eine zweite, doppelte Verrechnung möglich.
* Schon erstellte doppelte Belege aus der Zeit vor 0.6.54 werden nicht verändert; sie sind von Hand
  zu stornieren.

## Betroffene Dateien

* `shareomat/database/billing.py` (`release_billing_run`, `overlapping_released_runs`,
  `overlap_text`), `shareomat/database/invoicing.py` (`issue_problems`)
* `shareomat/web/pages/billing.py`, `shareomat/web/templates/billing/detail.html`, `preview.html`
* Tests: `tests/test_billed_once.py`
