# ADR-0039: Beträge auf 1 Rappen, keine 5-Rappen-Rundung

## Status

Angenommen (13.12.2026, Entscheid des Betreibers nach eigener rechtlicher Abklärung). Keine Codeänderung:
hält das bestehende Verhalten fest, damit die Frage nicht erneut aufkommt.

## Kontext

Bei der ersten Rechnungsstellung (November 2026) fiel auf, dass die Beträge auf Rechnungen und Gutschriften
nicht auf 5 Rappen gerundet sind. Shareomat rundet jeden Beleg auf 1 Rappen (0.01 CHF), seit 0.6.22 einmal pro
Beleg aus exakt gerechneten Beträgen, mit Rappenabstimmung (`_allocate_cents`, siehe
`docs/money-balance-admin-fee.md`).

## Entscheidung

Die 1-Rappen-Rundung bleibt unverändert. Eine Rundung auf 5 Rappen wird nicht eingeführt.

## Rechtliche Grundlage (Abklärung des Betreibers, 13.12.2026)

* **Art. 1 WZG** (Bundesgesetz über die Währung und die Zahlungsmittel, SR 941.10): Der Schweizer Franken ist in
  100 Rappen eingeteilt.
* **Bargeldlose Zahlungen:** Es besteht keine Pflicht, auf 5 Rappen zu runden. Die 5-Rappen-Rundung betrifft
  Bargeld.
* **Art. 19f und 19g StromVV** (Stromversorgungsverordnung, SR 734.71, Bestimmungen zur LEG): enthalten keine
  Rundungsvorschrift.

Needs verification: Den Wortlaut dieser Artikel hat Shareomat nicht selbst nachgelesen (fedlex.admin.ch ist
ohne Browser mit JavaScript nicht lesbar, Versuch vom 13.12.2026). Die Aussagen stammen aus der Abklärung des
Betreibers.

Selbst gelesen (13.12.2026): Die FAQ des SIX-Validierungsportals für die QR-Rechnung nennen als Regel für den
Betrag «Der Betrag muss zwischen 0.01 und 999999999.99 liegen», mit zwei Nachkommastellen. Eine QR-Rechnung
nimmt also Beträge auf den Rappen genau an.

## Begründung

* Die Belege werden bargeldlos bezahlt (QR-Zahlteil) und ausbezahlt.
* Die Rappenabstimmung geht nur mit 1 Rappen exakt auf: Summe der Rechnungen = gerundete Summe der
  Bezugsbeträge, Summe der Gutschriften = gerundete Summe der Vergütungen. Eine 5-Rappen-Rundung bräuchte eine
  Regel, wohin die Differenz geht.

## Konsequenzen

* Kleine Beträge wie CHF 0.07 sind zulässig und werden so in Rechnung gestellt bzw. gutgeschrieben.
* Wer später eine andere Rundung will (z. B. weil ein Vertrag sie verlangt), braucht ein neues ADR, das diese
  Entscheidung ersetzt, und eine Regel für die Rundungsdifferenz in der Rappenabstimmung.

## Betroffene Dateien

* Keine Codeänderung. Bestehend: `shareomat/database/billing.py` (`_allocate_cents`, `_round4`),
  `docs/money-balance-admin-fee.md`.
