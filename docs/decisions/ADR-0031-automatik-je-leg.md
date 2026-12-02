# ADR-0031: Automatik je LEG, ein Schalter pro Schritt

## Status

Angenommen (02.12.2026, Entscheide des Betreibers). Umsetzung von E8 (Schritt P14). Gebaut in 0.6.55.

Verhältnis zu anderen ADRs:

* **ADR-0011 Punkt 3** («Gesendet wird nur auf Knopfdruck … Es gibt keinen automatischen Versand»):
  für Rechnungen und Gutschriften **ersetzt durch diesen ADR**, sobald der E-Mail-Schritt auf «echt»
  steht. Für Stornobelege, Mahnungen, Willkommen und Mitteilungen gilt er weiter. Die Punkte 5 bis 8
  (Empfänger, Protokoll, «Ergebnis unklar», kein zweiter Anspruch) gelten unverändert.
* **ADR-0001, ADR-0013, ADR-0030:** gelten. Die Automatik ruft dieselben Funktionen auf wie die Seiten.

## Kontext

* Der Betreiber will die Automatik Schritt für Schritt auf der echten Installation erproben.
* Die alten Schalter (`auto_create_billing`, …) wurden gespeichert, wirkten aber nie. Ein alter
  gespeicherter Wert darf nichts einschalten.

## Entscheidung

1. **Ein Schalter pro Schritt, unabhängig voneinander**, je LEG, alle aus. Neue Schlüssel
   (`automation.…`); die alten bleiben ohne Wirkung.

   | Schritt | tut | tut nie |
   |---|---|---|
   | Abrechnung erstellen | einen Entwurf je abgeschlossenem Monat, sobald die Monatslieferung da ist und kein harter Prüfpunkt besteht | freigeben; einen zweiten Entwurf; einen stornierten Monat wiederholen |
   | Rechnungen erstellen | alle Belege einer freigegebenen Abrechnung | Belege einer mit Begründung freigegebenen Abrechnung; Ersatz für stornierte Belege |
   | E-Mail versenden | Rechnungen und Gutschriften senden | Mahnungen, Stornobelege, schon Zugestelltes |

2. **Die Freigabe bleibt von Hand.** Es gibt dafür keinen Schalter.
3. **E-Mail mit drei Stellungen:**
   * **aus**;
   * **Test:** alles an eine eingetragene Adresse, «[TEST]» im Betreff, TEST-Stempel auf dem PDF. Nichts
     gilt als zugestellt, im Versandprotokoll steht nichts. Der QR-Teil im Test-PDF ist der echte;
   * **echt:** an die Teilnehmer, nach einer Wartezeit ab dem Erstellen (Standard 24 Stunden,
     einstellbar 0 bis 168). Einschalten und «Jetzt ausführen» verlangen jedes Mal das Passwort.
4. **Ab Monat:** Ältere Monate rührt sie nie an. Standard ist der letzte abgeschlossene Monat.
5. **Vor der ersten E-Mail einer Abrechnung wird alles geprüft**, sonst geht keine hinaus: Adressen,
   Prüfsummen, früherer Versand, Bankkonto unverändert, die heutigen Daten ergeben noch das
   freigegebene Ergebnis. Fehlt eine Adresse: Papier zustellen und die Zustellung erfassen, dann gehen
   die übrigen.
6. **Sie hält sich an** bei einem fehlgeschlagenen oder unklaren Versand, einem unerwarteten Fehler,
   einer fremden oder älteren Datenbank und nach einer Wiederherstellung. Weiter geht es nur mit
   Passwort. Ein fehlgeschlagener oder unklarer Beleg wird nie automatisch noch einmal gesendet.
7. **Fehlt etwas** (Monatslieferung, Bankkonto, Adresse, Postfach), wartet sie und sagt warum.
8. **Schutz vor doppeltem Versand:** Im Datenordner `state` liegt eine Kennung der Installation und je LEG
   die Zahl der begonnenen Sendungen, ausserhalb der Datenbank und der Sicherung. Passt die Kennung nicht
   oder ist die Datenbank älter, hält sie an. Grenze: Wird der `state`-Ordner mitkopiert oder
   mitzurückgespielt, merkt sie es nicht.
9. **Probelauf** sagt, was ein Schritt jetzt täte, und ändert nichts. **Jetzt einmal ausführen** führt
   einen Schritt sofort aus, auch wenn sein Schalter aus ist.
10. **Alles anhalten** ohne Passwort, für alle, die Abrechnungen freigeben dürfen.
11. **Recht `automation.manage`:** Installations-Admin und LEG-Verwaltung. Alles steht im
    Änderungsprotokoll, Handlungen der Automatik mit Urheber «Automatik».
12. **Eine Kontrollseite von oben nach unten** (Wunsch des Betreibers, 02.12.2026), in der Reihenfolge eines
    Monats: Messdaten abholen, Abrechnung erstellen, freigeben (von Hand), Rechnungen erstellen, E-Mail,
    Meldung bei Problemen, automatische Sicherung. Die Schalter für das Abholen und die Sicherung
    speichern wie bisher auf ihren eigenen Seiten, mit deren Rechten, und kommen hierher zurück. Sie dient
    dem Erproben und kann später wieder wegfallen.
13. **Meldung bei Problemen**, eigener Schalter: eine E-Mail an die eingetragene Adresse des Betreibers,
    wenn sich die Automatik selbst angehalten hat. Einmal je Anhalten, nie an Teilnehmer, nicht beim
    Anhalten von Hand. Schlägt die Meldung fehl, steht das im Verlauf; sie wird nicht wiederholt.
14. **Zeitpunkt:** Sie schaut jede Minute nach. Teure Prüfungen laufen nur, wenn sich Stamm- oder
    Messdaten geändert haben.

## Nicht Teil dieser Entscheidung

* Automatische Freigabe, Mahnungen, Auszahlungen. Shareomat erteilt nie einen Bankauftrag.
* Neue Belege nach «stornieren und neu berechnen» erst nach zugestelltem Stornobeleg: vom Betreiber auf
  später verschoben (02.12.2026), damit das Erproben einfach bleibt.

## Konsequenzen

* Needs verification: Die Erkennung der Monatslieferung ist eine Annahme, bis die erste echte da ist
  (O1–O7). Bis dahin ist ein leerer Wartezustand möglich.
* Die Zustellung eines automatisch gesendeten Belegs steht im Versandprotokoll wie bisher als «von
  Shareomat gesendet»; dass es die Automatik war, steht im Änderungsprotokoll.

## Betroffene Dateien

* `shareomat/database/automation.py`, `shareomat/automation_job.py`,
  `shareomat/web/pages/automation.py`, `shareomat/web/templates/automation/edit.html`, `main.py`
* `shareomat/database/billing.py` (`save_draft(unless=)`), `shareomat/database/backup.py`
  (`_after_restore`), `shareomat/core/delivery/document_mail.py` (`test_document_mail`),
  `shareomat/web/pages/invoices.py`, `shareomat/security/`, `shareomat/web/navigation.py`
* Tests: `tests/test_automation_p14.py`
