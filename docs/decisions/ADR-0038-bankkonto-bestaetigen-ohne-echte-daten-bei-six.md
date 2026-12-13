# ADR-0038: Bankkonto bestätigen: Banking-App, Passwort, keine echten Daten bei SIX

## Status

Angenommen (13.12.2026, Entscheid des Betreibers). Gebaut in 0.6.65.

Verhältnis zu anderen ADRs:

* **ADR-0011** («Muster-PDF … im SIX-Validierungsportal prüfen»): Mit echten Bankdaten gilt das nicht mehr.
  Das Muster-PDF mit dem eigenen Konto wird mit einer Banking-App gescannt; im SIX-Portal nur das fiktive Muster.
* **Passwort erneut für Bankkonto-Änderungen** (10 Minuten, `RECENT_AUTH_MINUTES`, `docs/Anleitung_Zugang.md`):
  gilt für «Speichern». Beim Bestätigen wird das Passwort jetzt immer verlangt.

## Kontext

Bei der ersten Rechnungsstellung (November 2026) liess sich das Bankkonto nicht bestätigen:

* Nach «Speichern» mit Passwort blendete die Seite das Passwortfeld beim Bestätigen aus, weil die letzte
  Eingabe jünger als 10 Minuten war. Der Scan mit der Banking-App dauerte länger; beim Klick auf «Zahlungsangaben
  bestätigen» verlangte der Server das Passwort, ohne dass es ein Feld dafür gab.
* Die Fehlermeldung erschien auf der Übersicht statt auf der Seite «Einstellungen» und war beim Zurückkehren weg.
* Die Belegvorschau sagte «Bankdaten fehlen», obwohl die Daten erfasst und nur nicht bestätigt waren.
* Die Anleitung verlangte, den Musterzahlteil mit dem eigenen Konto im SIX-Validierungsportal zu prüfen. Die
  Nutzungsbedingungen des Portals (gelesen 13.12.2026) sagen: «Auf der Validierungsplattform … dürfen keinerlei
  Bankkundendaten verwendet werden.» und «Es dürfen ausschliesslich rein fiktive, anonymisierte oder
  synthetisiert erstellte Daten verwendet werden.» Laut Disclaimer prüft das Portal hochgeladene Payloads/Bilder
  gegen die Implementation Guidelines; auch nach erfolgreicher Prüfung gibt es «keine Gewähr», dass Banken die
  Rechnung verarbeiten.

## Entscheidung

1. **Bestätigen mit Passwort, immer:** Das Formular «Zahlungsangaben bestätigen» zeigt das Passwortfeld immer
   (angemeldeter Benutzer), und der Server prüft das Passwort bei jeder Bestätigung, auch innerhalb der
   10 Minuten.
2. **Fehler bleiben sichtbar:** Ein Fehler in den beiden Bankkonto-Formularen führt zurück auf «Einstellungen»
   (`return_to=invoice_settings`), wo die Meldung steht.
3. **Richtige Beschriftung:** Sind Kontoinhaber, Adresse und IBAN erfasst, aber nicht bestätigt, heisst es
   «Zahlungsangaben noch nicht bestätigt» (Belegvorschau, Platzhalter des Zahlteils) und der Schritt im
   Monatsabschluss «Bankkonto bestätigen». «Bankdaten fehlen» nur, wenn sie wirklich fehlen.
4. **Prüfung der eigenen Daten mit der Banking-App:** Bestätigt werden Bankabgleich und Scan mit einer
   Banking-App. Das SIX-Portal ist kein Teil der Bestätigung mehr.
5. **Fiktiver Musterzahlteil für SIX (freiwillig):** Unter «Einstellungen» und als PDF
   (`/invoices/sample/pdf?kind=six`) ein Zahlteil nur mit erfundenen Daten («Muster LEG», «Max Muster»,
   Beispiel-IBAN), erzeugt mit demselben Code wie die Rechnungen. Ist das eigene Konto eine QR-IBAN, nimmt das
   Muster eine Beispiel-QR-IBAN, damit derselbe Weg (QRR-Referenz) geprüft wird.

## Begründung

* Eine Bestätigung, die nach einem langen Scan still scheitert, ist schlimmer als eine Passwortabfrage mehr.
* Mit dem fiktiven Muster bleibt die SIX-Prüfung des Programms möglich, ohne gegen die Nutzungsbedingungen
  des Portals zu verstossen.

## Was nicht gesichert ist

* Assumption: Die Beispiel-IBAN und die Beispiel-QR-IBAN (dieselben wie in den Tests) sind veröffentlichte
  Beispielnummern und gehören niemandem. Needs verification.
* Welche Dateiformate das SIX-Portal annimmt und ob es ein Konto verlangt, steht auf seinen Seiten nicht
  (gelesen 13.12.2026). Ob das PDF dort angenommen wird, ist nicht geprüft.

## Betroffene Dateien

* `shareomat/database/invoicing.py` (`payment_problems`, `six_sample_payment_part`, Schritt «Bankkonto
  bestätigen», `qr_unconfirmed`)
* `shareomat/web/pages/invoices.py`, `shareomat/web/server.py` (`return_to=invoice_settings`)
* `shareomat/web/templates/invoices/list.html`, `issue_preview.html`, `qr_payment_part.html`,
  `pdf_six_sample.html` (neu)
* Tests: `tests/test_bank_confirm_0665.py`, `tests/test_invoicing.py`
