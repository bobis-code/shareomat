# SDAT-CH: Messdaten des Netzbetreibers

Stand 16.12.2026, Shareomat 0.6.67.

Dieses Dokument beschreibt, welche Messdaten der Netzbetreiber einer LEG schickt, was davon bestätigt ist und
was Shareomat damit macht. Es gilt für SDAT-CH 2025. Die Angaben zum Versand stammen von EBL; andere
Netzbetreiber können es anders handhaben.

So ist jede Aussage gekennzeichnet:

| Zeichen | Bedeutung |
|---|---|
| **Bestätigt** | schriftlich vom Netzbetreiber oder von Swisseldex, in den VSE-Unterlagen gelesen oder an echten Dateien geprüft. Die Quelle steht dabei |
| **Entscheid** | vom Betreiber der LEG so festgelegt, mit ADR |
| **Annahme** | plausibel, aber nicht bestätigt |
| **Offen** | noch nicht beantwortet oder noch nicht gebaut |

Echte Messdaten gehören nie ins Repository. Geprüft wird nur lesend und maskiert.

---

## 1. Das Wichtigste

* **E66** sind die Viertelstundenwerte je Messpunkt. Damit wird abgerechnet.
* **E31** sind die Viertelstundensummen der ganzen LEG. Damit wird kontrolliert.
* E66 kommen **täglich**, so wie gemessen. Sie können gestörte oder falsche Werte enthalten.
* E31 kommt **einmal im Monat, am 3. Arbeitstag** des Folgemonats, und nur wenn der Netzbetreiber den Monat
  bereinigt hat. **Mit der E31 gelten die Daten des Monats als plausibilisiert** und dürfen für die interne
  Abrechnung verwendet werden.
* Stimmen die E66 in der Summe nicht mit der E31 überein, fehlen korrigierte E66. Dann beim Netzbetreiber melden.

```text
Netzbetreiber → Swisseldex Datahub → Shareomat: Empfang → Archiv → Import → Prüfung → Abrechnung
```

---

## 2. Was der Netzbetreiber liefert

### 2.1 Versand

| Punkt | Tagesversand E66 | Monatsversand E31 |
|---|---|---|
| Inhalt | jeder Messpunkt einzeln, Bezug und Einspeisung, je Total, LEG-Energie und Restenergie | dieselben sechs Reihen als Summe der LEG |
| Zeitraum | jeweils die letzten 5 Tage | der ganze Kalendermonat |
| Termin | täglich | 3. Arbeitstag des Folgemonats |
| Qualität | 1:1 versendet, nicht bereinigt | nur möglich, wenn kein ungültiger Wert vorliegt |
| Verwendung | Grundlage der Abrechnung, sobald die E31 da ist | Bestätigung und Kontrolle des Monats |

### 2.2 Bestätigungen des Netzbetreibers

Zwei schriftliche Antworten an den Betreiber, sinngemäss und nur der technische Inhalt.

| Nr. | Bestätigt | Antwort vom |
|---|---|---|
| N1 | Der Versand richtet sich nach den Vorgaben des VSE | 16.12.2026 |
| N2 | Die täglichen Daten werden 1:1 versendet und können gestörte oder Fehlwerte enthalten | 16.12.2026 |
| N3 | Der Monatsversand geht nur hinaus, wenn kein ungültiger Status vorliegt. Ungültig sind fehlende, vorläufige, gestörte und negative Werte | 16.12.2026 |
| N4 | «Mit Erhalt des Monatsversands E31 sind die Daten plausibel.» Sie dürfen für die interne Abrechnung und zum Abgleich der Rechnungen des Netzbetreibers verwendet werden | 16.12.2026 |
| N5 | Der Monatsversand ist auf den **3. Arbeitstag** eingestellt | 16.12.2026 |
| N6 | Ist die E31 am 3. Arbeitstag nicht da, sind die Daten noch nicht plausibilisiert und der Versand verzögert sich | 16.12.2026 |
| N7 | Werden beim Monatsabschluss Werte korrigiert, veranlasst der Netzbetreiber in der Regel einen Nachversand der korrigierten E66 | 16.12.2026 |
| N8 | Stimmen Monatsdaten und Summe der Tagesdaten nicht überein, umgehend melden: Dann fehlen noch korrigierte E66 | 16.12.2026 |
| N9 | Im November 2026 gab es technische Probleme beim Datenversand der LEGs. Die Daten wurden von Hand nachgeliefert | 14.12.2026 |

Das Datum ist der Tag, an dem die Antwort hier festgehalten wurde.

**Auslegung:** Der Netzbetreiber nennt als Monatsversand nur die E31. Eine eigene E66-Lieferung für den ganzen
Monat hat er weder angekündigt noch geschickt. Dass sie fehlt, ist darum kein Mangel der Daten.

**Nicht beantwortet:**

* Wie eine Korrektur gekennzeichnet ist (Status 5 «Replace» oder eine neue Lieferung mit Status 9).
* Ob nach dem Monatsversand noch Werte ändern können. Shareomat meldet es, wenn es geschieht (siehe 5).

### 2.3 Ablauf am Monatsende

1. **Ab dem 3. Arbeitstag:** Ist die E31 für den Vormonat da? Wenn nein, warten. Der Netzbetreiber hat die Daten
   noch nicht plausibilisiert (N6).
2. **E31 da:** Sind die E66 für jeden Tag vollständig, und stimmt ihre Summe mit der E31 überein (bis auf
   Rundung, siehe 4.4)? Wenn nein, beim Netzbetreiber melden, dass korrigierte E66 fehlen (N8).
3. **Beides stimmt:** Die Daten sind plausibilisiert (N4). Der Monat kann abgerechnet werden.

### 2.4 Geprüft am ersten echten Monat (November 2026)

| Beobachtung an den echten Dateien | Passt zu |
|---|---|
| Die E31 für den 01.–30.11. kam am 03.12.2026, dem 3. Arbeitstag | N5 |
| Für den 01.–06.11. enthielt die E31 Energie, die E66 fehlten. Sie kamen mit der Nachlieferung vom 14.12.2026 | N8, N9 |
| Die Nachlieferung kam in drei E66-Dateien (01.–15.11., 16.–30.11., 01.–13.12.) und einer E31. Die E31 ist Wert für Wert gleich wie die vom 03.12. | N4 |
| Kein schon gelieferter E66-Wert hat sich durch die Nachlieferung geändert | – |
| Summe der E66 gegen E31: an jedem Tag höchstens 0.001 kWh Abweichung | N4 |
| Tagesdateien, Nachlieferung und E31 tragen dieselben Kennzeichen (Status 9, Geschäftsgrund C40, keine Qualitätscodes). Am Kennzeichen ist nicht erkennbar, ob ein Wert plausibilisiert ist. **Erkennbar ist es nur an der E31** | N2, N4 |

Damit ist der November 2026 vollständig und plausibilisiert.

### 2.5 Vergleich mit den VSE-Unterlagen

VSE SDAT-CH, Messdatenaustauschprozesse 2025, Abschnitte 1.12 (E66) und 1.13 (E31): E66 täglich für die letzten
5 Tage, nicht plausibilisiert «für Informationszwecke»; plausibilisiert spätestens bis Ende des
**5. Arbeitstags** nach dem Liefermonat. EBL ist mit dem 3. Arbeitstag früher. In welcher Form die
plausibilisierten E66 kommen, legt der VSE-Text nicht fest.

---

## 3. Was Shareomat damit macht

### 3.1 Abrechnung

* Abgerechnet werden nur die offiziellen E66-Werte, mit der Aufteilung des Netzbetreibers (ADR-0008, ADR-0012).
  Shareomat teilt nicht selbst auf.
* Eine Viertelstunde, in der bei einem berechtigten Messpunkt ein Wert fehlt, wird für die ganze LEG nicht
  abgerechnet. Freigabe nur mit Begründung (ADR-0013).
* Hart gesperrt, also auch mit Begründung nicht freigebbar, ist die Abrechnung unter anderem bei vorläufigen Werten
  (Code 21), bei Total ≠ LEG + Rest über die Rundung hinaus, bei einem Tag ohne LEG-Preis und bei unbekannten
  Messpunkten.
* Eine freigegebene Abrechnung wird nie geändert (ADR-0001).

### 3.2 Prüfpunkte bei der Freigabe

Vorschau und Abrechnung zeigen die Prüfpunkte als Tabelle, nach Ursache gruppiert, mit den betroffenen Tagen.
Jeder Punkt braucht seine eigene Begründung (ADR-0035, ADR-0036).

| Prüfung | Ergebnis |
|---|---|
| Keine E31 für den ganzen Kalendermonat | Begründung nötig; der Monat ist nicht bestätigt |
| Tage mit E31, aber ohne E66 | Begründung nötig; die LEG-Energie dieser Tage wird nicht abgerechnet |
| Tage mit E66, für die eine vorhandene E31 keine Werte enthält | Begründung nötig; keine Kontrolle möglich |
| Summe der E66 weicht in einer Viertelstunde um mehr als Rundung von der E31 ab | Begründung nötig; beim Netzbetreiber melden |
| Abweichung innerhalb der Rundung (4.4) | nur ein Hinweis |

### 3.3 Ablauf in Shareomat

Entscheid, **ADR-0040**, ab Version 0.6.67:

| Stelle | Verhalten |
|---|---|
| Startseite | erwartet die E31 um den 3. Arbeitstag; danach «Der Versand verzögert sich»; nach dem 5. Arbeitstag lässt sich der Monat mit Begründung abrechnen |
| Automatik, Schritt «Abrechnung» | legt den Entwurf an, sobald die E31 da ist, die E66 vollständig sind und die Summen stimmen; sonst wartet sie und sagt, was zu melden ist |
| Entwurf | bleibt freigebbar, solange Werte und Prüfpunkte gleich sind, auch wenn neue Dateien gekommen sind |
| Freigegebene Abrechnung | Hinweis «Korrekturabrechnung prüfen» nur, wenn sich Mengen, Preise oder Beträge ändern oder ein neuer Prüfpunkt dazukommt |

### 3.4 Anzeige

Unter **Energie & Analyse → Analyse**:

* **Summen & Auswertung:** je Messpunkt und Zeitraum Bezug und Einspeisung, je Total / LEG / Netz, mit
  Vollständigkeit und der Prüfung Total = LEG + Netz. Erwartet werden Daten nur an Tagen, an denen der
  Teilnehmer in der LEG ist. Gelesen wird aus einer Tagestabelle, die nach jedem Import nachgeführt wird
  (ADR-0033).
* **Messwerte:** ein Messpunkt je Viertelstunde, Stunde oder Tag. ⓘ zeigt alle Lieferungen einer Viertelstunde
  und welcher Wert gilt.

---

## 4. Aufbau der Nachrichten

Quelle: VSE-Paket «Beispieldaten (SDAT-CH 2025)», Stand 04.12.2025, mit XSDs und Beispielen, dazu
«Messdatenaustauschprozesse» 1.12/1.13 und Anhang 1. **Bestätigt** an den echten Dateien: E66 und E31 von EBL werden
ohne Fehler gelesen. Umgesetzt in [`sdat_ch.py`](../shareomat/core/pipeline/raw/sdat_ch.py).

### 4.1 Kopf

| Feld | Wert |
|---|---|
| Namespace | `http://www.strom.ch`; erkannt am Namespace, nie am Präfix |
| Wurzel | `ValidatedMeteredData_16` (E66), `AggregatedMeteredData_13` (E31) |
| Dokument-ID | `InstanceDocument/DocumentID`, je Zeitreihe zusätzlich `MeteringData/DocumentID` |
| Absender-Rolle | MDR bei E66, DEA bei E31 (an den echten Dateien gesehen) |
| Empfänger | EIC des LEG-Vertreters, Rolle `CEM` (Community Energy Manager) |
| Geschäftsgrund | `C40` |
| Status | `9` Original, `5` Replace, `1` Cancellation. Bisher kam nur `9` |

Der **EIC** bezeichnet den Empfänger im Datenaustausch. Die **CommunityID** bezeichnet die einzelne LEG, der
Netzbetreiber vergibt sie (Muster `[0-9]{6}-[0-9A-Z]{6}`). Ein Dokument kann mehrere LEGs enthalten.

### 4.2 Zeitreihen

| Produkt-ID | Bedeutung | In Shareomat |
|---|---|---|
| `8716867000030` | Total, am Messpunkt gemessen | `total` |
| `2404050010123` | LEG-Energie, in der LEG geteilt | `local` |
| `2404050010124` | Restenergie | `residual` |

* **Richtung:** bei E66 über `ConsumptionMeteringPoint` / `ProductionMeteringPoint`, bei E31 über E17 (Verbrauch) /
  E18 (Einspeisung). Nie über das Vorzeichen.
* Jeder Messpunkt hat beide Richtungen, auch ein reiner Bezüger. Dessen Einspeisung ist dann 0.
* **LEG-Typ:** `CT01` Basis-LEG, `CT02` zusammenfassende Rechnung. Bisher kam nur `CT01`.
* **Einheit:** nur kWh, höchstens 3 Nachkommastellen. Negative Werte weist der Import ab.
* **Zeit:** `Interval` in UTC, 15 Minuten, Position n = Beginn + (n−1) × 15 Minuten. Jede Position genau einmal.
  Bei der Zeitumstellung hat ein Tag 92 oder 100 Viertelstunden.

Bekannte Abweichung im VSE-Beispiel 1_12_3: Zwei Produktionsblöcke tragen die Produkt-ID «Total» statt LEG- und
Restenergie. Shareomat weist so ein Dokument als mehrdeutig ab (`DUPLICATE_SERIES`) und rät nicht.

### 4.3 Qualitätscodes

Zulässig sind `21` (vorläufig) und `56` (Ersatzwert); ohne Code ist es ein normaler Wert. EBL hat bisher keinen
Code gesetzt, auch nicht bei den nicht plausibilisierten Tageswerten.

### 4.4 Rundung

Der Netzbetreiber rundet jeden Wert einzeln auf 0.001 kWh. Darum gelten als Rundung und nicht als Fehler:

| Prüfung | Toleranz |
|---|---|
| Total − (LEG + Rest) je Viertelstunde | 0.001 kWh |
| Bezogene gegen gelieferte LEG-Energie je Viertelstunde | 0.0005 kWh je gerundetem Wert |
| Summe der E66 gegen E31 je Viertelstunde und Fluss | (Anzahl Messpunkte + 1) × 0.0005 kWh, also 0.001 kWh bei zwei und 0.002 kWh bei drei Messpunkten (ADR-0040) |

Die Toleranzen sind ein **Entscheid**, der Netzbetreiber hat sich dazu nicht geäussert. Die Aufteilung selbst wurde
an echten Werten gegen Art. 19g Abs. 4 StromVV nachgerechnet (November 2026): höchste Abweichung 0.0005 kWh.

---

## 5. Import, und welcher Wert gilt

Umgesetzt in [`sdat_import.py`](../shareomat/core/collector/sdat_import.py) und
[`sdat_store.py`](../shareomat/database/sdat_store.py).

* **Ganz oder gar nicht:** Eine Datei wird vollständig importiert oder abgewiesen. Der Grund bleibt sichtbar, beim
  nächsten Lauf wird sie erneut geprüft.
* **Abgewiesen** wird unter anderem bei falschem Empfänger, falscher Rolle oder falschem Geschäftsgrund, bei einem
  unbekannten Messpunkt und bei einer anderen CommunityID als bisher.
* **Reihenfolge:** Die CommunityID ergibt sich aus der ersten E66. Eine E31 wartet, bis diese da ist.
* **Doppelte Dateien** werden an der SHA-256-Prüfsumme erkannt.
* **Alle Lieferungen bleiben gespeichert** (`metering.db`). Je Viertelstunde gilt die neueste. Ein vorläufiger Wert
  ersetzt nie einen normalen. Ein Storno (Status 1) entfernt den Wert, den es wiederholt.
* **Neue Werte zu einer freigegebenen Abrechnung** ändern diese nicht. Shareomat meldet «Korrekturabrechnung prüfen».
  Eine neue Datei mit gleichen Werten löst keine Meldung aus (ADR-0040).
  Korrigiert wird mit Storno und neuer Abrechnung (ADR-0001, ADR-0030).

**Annahme:** Ein Storno wiederholt genau die Reihen, die es aufhebt. Bisher kam keines.

**Sicherheit:** SDAT-Dateien sind fremde Eingaben. Dokumente mit DOCTYPE oder ENTITY werden abgewiesen, ebenso solche
über 64 MB. Jedes verwendete Element wird gegen Typ und Codeliste der XSDs geprüft, alles andere wird abgelehnt. Eine
vollständige XSD-Validierung gibt es nicht; sie bräuchte den ganzen VSE-, UNECE- und eCH-Schemasatz und eine
zusätzliche Bibliothek.

---

## 6. Empfang über Swisseldex

Umgesetzt in `swisseldex_ftpes.py` und `swisseldex_receiver.py` (`shareomat/core/collector/`).

### 6.1 Einrichten und Bedienen

* **Zugang:** Add-on-Optionen, Abschnitt `swisseldex`, eigenständig in `config.yaml`. Das Passwort steht nie in
  `shareomat.db`. Alles ist ab Werk ausgeschaltet.
* **Seite «Externe Daten»:** Status, «Verbindung testen», «Jetzt synchronisieren», «Automatisch abholen» mit Intervall
  (1/3/6/12/24 Stunden, sofort wirksam), Protokoll und empfangene Dateien.
* Jede Synchronisation importiert neue Dateien sofort. Sie erstellt nie eine Abrechnung.
* Nach 7 Tagen ohne erfolgreiche Synchronisation erscheint auf jeder Seite ein Hinweis.

### 6.2 Archiv

* Jede Datei liegt byte-genau unter `<state>/swisseldex/received/<SHA-256-Präfix>_<Dateiname>`.
* Gleicher Inhalt unter neuem Namen wird nicht doppelt abgelegt. Gleicher Name mit neuem Inhalt wird als zweite Datei
  behalten und gekennzeichnet.
* Zustand und Protokoll stehen in `<state>/swisseldex/state.json`. Ist die Datei beschädigt, hält der Empfang an.
* Nicht heruntergeladen werden Dateien über 50 MB, unzulässige Dateinamen und andere Endungen als `.xml`, `.txt` und
  `.csv` (auch mit `.gz`).

### 6.3 Regeln des Datahubs

| Punkt | Stand | Quelle |
|---|---|---|
| Empfangsbestätigungen erzeugt der empfangende Server automatisch. Shareomat sendet keine | **Bestätigt** | Swisseldex-Support, 23.11.2026 |
| Die Nachrichten an die LEG wurden ordnungsgemäss zugestellt | **Bestätigt** | Swisseldex-Support, 23.11.2026 (TransferLogReport) |
| Nachrichten bleiben höchstens 30 Tage auf dem Server | **Bestätigt** | Swisseldex-Support, 23.11.2026 |
| Mit dem «empfangenden Server» ist der FTPES-Server beim Datahub gemeint | **Annahme** | Auslegung der Antwort |

* EBL verlangt in jeder Nachricht eine Empfangsbestätigung (`isIntelligibleCheckRequired`). Das ist auch in den
  VSE-Beispielen so.
* Shareomat löscht, verschiebt und lädt auf dem Datahub nichts. Ein Löschen bräuchte ein eigenes ADR.
* Zwischen zwei Anmeldungen liegen mindestens 61 Sekunden. Ein abgebrochener Download beginnt neu.
* Fehlermeldungen des Datahubs gehen an die Kontakt-E-Mail-Adresse des Marktpartners (Benutzerhandbuch v3.5.0,
  Kap. 3.5). Diese Adresse muss gelesen werden.
* Nach 30 Tagen gibt es die Originale nur noch im Archiv und in der Rohdatensicherung. Darum regelmässig
  synchronisieren.

---

## 7. Rohdatensicherung auf einem Netzwerkspeicher (ADR-0010)

Jede abgeholte Datei wird **vor** jeder Verarbeitung unverändert auf einen Netzwerkspeicher kopiert, zum Beispiel
OpenMediaVault. Einstellbar unter **System → Einstellungen → Rohdatensicherung**:

* **Modus «Aus (Übergang)»:** Die Originale liegen nur im lokalen Archiv.
* **Modus «Pflicht»:** Ohne geprüfte Sicherung wird nichts archiviert oder importiert.
* **Netzwerkspeicher:** in Home Assistant unter Einstellungen → System → Speicher mit Verwendung **«Freigabe»**
  hinzufügen; er erscheint als `/share/<Name>`. Angeboten werden nur echte Netzwerk-Mounts (cifs, smb3, nfs, nfs4).
* **Unterordner:** vorbelegt `swisseldex-rohdaten`, darunter Monatsordner nach dem Datum im Dateinamen.

Ablauf pro Datei:

1. In eine lokale Zwischendatei herunterladen.
2. Nach dem Schliessen der Swisseldex-Sitzung exklusiv auf den Speicher kopieren.
3. Zurücklesen und per SHA-256 und Grösse vergleichen.
4. Erst dann die Prüfdatei `<Name>.sha256` anlegen.
5. Erst dann archivieren und importieren.

Grundsätze:

* Shareomat überschreibt, benennt um und löscht auf dem Speicher nie etwas.
* Eine abgebrochene Kopie, die genau der Anfang des Originals ist, wird beim nächsten Lauf fertiggestellt. Jede andere
  Datei unter dem Namen bleibt unberührt; die Meldung sagt, was zu tun ist.
* **«Speicher testen»** legt eine Testdatei in `verbindungstest/` an, liest sie zurück und prüft, dass Überschreiben
  verhindert wird. Beim Umschalten auf «Pflicht» läuft der Test automatisch.
* Schon empfangene Dateien werden beim Umschalten auf «Pflicht» nachgesichert.
* Fehlgeschlagene Sicherungen stehen als Warnung auf jeder Seite.

Grenzen: Der Schutz steckt nur im Code. Der Speicher-Benutzer könnte Dateien ändern oder löschen, solange auf dem
Speicher kein eigener Schutz eingerichtet ist (Samba `vfs_worm`, Snapshots).

---

## 8. Offene Punkte

| Nr. | Punkt | Was fehlt |
|---|---|---|
| A2 | Kennzeichnung von Korrekturen und Stornos (Status 5 und 1) | erste echte Korrektur, oder Antwort des Netzbetreibers |

Erledigt sind die früheren Fragen O1 bis O7:

| Nr. | Frage | Ergebnis |
|---|---|---|
| O1 | Anmeldung am Datahub | funktioniert (November 2026) |
| O2 | Echte E66 und E31 empfangen und importieren | funktioniert für beide (Dezember 2026) |
| O3 | Total = LEG + Rest | nur bis auf Rundung, siehe 4.4 |
| O4 | Form von Korrekturen und Stornos | weiter offen als A2 |
| O5 | Empfangsbestätigung | geklärt, siehe 6.3 |
| O6 | Tageswerte ohne Qualitätskennzeichen | geklärt: Plausibilisiert ist ein Monat mit der E31, siehe 2.2 |
| O7 | Add-on-Image wird gebaut | funktioniert (November 2026) |

---

## 9. Quellen

* **Netzbetreiber (EBL):** zwei schriftliche Antworten an den Betreiber, hier festgehalten am 14.12. und 16.12.2026.
* **Swisseldex:** Antwort des Supports vom 23.11.2026; Benutzerhandbuch v3.5.0 vom 28.09.2026.
* **VSE SDAT-CH 2025:** Messdatenaustauschprozesse (1.12, 1.13), Anhang 1 «Acknowledgement und Error Handling»,
  XSDs und [Beispieldateien](https://www.strom.ch/system/files/media/documents/20251204-be-standardisierter-datenaustausch-ch-beispieldateien.zip),
  Stand 04.12.2025.
* **EIC:** [Swissgrid](https://www.swissgrid.ch/), [ENTSO-E](https://www.entsoe.eu/data/energy-identification-codes-eic/).

---

## 10. Frühere Abschnittsnummern

Bis zum 16.12.2026 enthielt dieses Dokument auch den Plan vom August 2026 und einen laufenden Verlauf. Beides steht
in der Git-Geschichte (letzter Stand: Commit `5107348`). Kommentare im Code und ältere ADRs nennen noch die alten
Abschnitte:

| Früher | Heute |
|---|---|
| §3, §4 Produkt-IDs, Richtung | 4.2 |
| §9, §10, §11 EIC, Rolle, Geschäftsgrund | 4.1 |
| §13 LEG-Typ | 4.2 |
| §14 Status, §28 Namespace | 4.1 |
| §15 Qualitätscodes | 4.3 |
| §22 Fehlerklassen | 5; die gültigen Codes stehen in `sdat_ch.py` und `sdat_import.py` |
| §25 E31 als Kontrolle | 3.2 |
| §32 Verifikation, O1–O7 | 4 und 8 |
| Phase 1 bis 9 (Umsetzungsplan) | entfällt, ist umgesetzt |
| «Erste echte Lieferungen», «Abrechnung ab 0.6.22» | 2.4 und 3 |
