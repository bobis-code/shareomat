# Architecture Decision Records

Grundlegende Architekturentscheidungen für Shareomat, siehe `AGENTS.md`
("Architecture Decision Records").

## Wann ein ADR

Nicht jede Codeänderung braucht ein ADR. Ein ADR lohnt sich, wenn eine
Entscheidung:

* mehrere Module/Schichten betrifft (nicht nur eine Funktion),
* schwer rückgängig zu machen ist,
* künftigen Bearbeitern (menschlich oder KI) sonst nicht erklärt, *warum*
  etwas so ist, wie es ist — nur der Code zeigt das *was*.

## Vorlage

```markdown
# ADR-NNNN: <Kurztitel>

## Status

Angenommen | Vorgeschlagen | Ersetzt durch ADR-XXXX

## Kontext

Ausgangslage und Hintergrund der Entscheidung.

## Problem

Was muss entschieden werden? Welche Risiken bestehen ohne Entscheidung?

## Entscheidung

Was wurde entschieden?

## Begründung

Warum wurde so entschieden? Welche Alternativen wurden verworfen, und
warum?

## Konsequenzen

Was folgt daraus — auch negative Konsequenzen/Trade-offs.

## Betroffene Dateien

Welche Module/Dateien sind direkt betroffen?

## Überprüfung

Wann oder unter welchen Umständen soll diese Entscheidung neu bewertet
werden?
```

## Dateikonvention

```text
docs/decisions/ADR-NNNN-kurzbeschreibung.md
```

`NNNN` vierstellig, aufsteigend. Bestehende ADRs werden nicht überschrieben
— eine revidierte Entscheidung bekommt einen neuen ADR mit Verweis
("Ersetzt durch ADR-XXXX") im alten.

## Bestehende ADRs

* [ADR-0001](ADR-0001-unveraenderliche-freigegebene-abrechnungslaeufe.md) —
  Freigegebene Abrechnungsläufe sind unveränderlich
* [ADR-0002](ADR-0002-rohformat-normalisierung.md) — Rohformat-Parser
  normalisieren auf ein gemeinsames internes Modell
* [ADR-0003](ADR-0003-raise-dont-guess-externe-formate.md) — "Raise, don't
  guess" bei unverifizierten externen Datenformaten
* [ADR-0004](ADR-0004-sparkplug-b-lokale-emsomat-shareomat-kommunikation.md)
  — MQTT 5.0 + Sparkplug B 3.0 für die lokale Emsomat↔Shareomat-Kommunikation
  (MQTT-Version ersetzt durch ADR-0006)
* [ADR-0005](ADR-0005-cross-house-sparkplug-b-zentraler-relay.md) —
  Cross-House-Kommunikation über zentralen Sparkplug-B-Relay
* [ADR-0006](ADR-0006-mqtt-3-1-1-fuer-sparkplug.md) — MQTT 3.1.1 statt 5.0
  für die Sparkplug-B-Kommunikation
* [ADR-0008](ADR-0008-offizielle-sdat-zuteilung-als-zweiter-abrechnungsweg.md) —
  Offizielle SDAT-Zuteilung als zweiter Abrechnungsweg (vorgeschlagen)
* [ADR-0009](ADR-0009-mitgliedschaft-getrennt-von-der-vertragsversion.md) —
  Mitgliedschaft getrennt von der Vertragsversion (Schema 18)
* [ADR-0010](ADR-0010-rohdatensicherung-swisseldex-auf-netzwerkspeicher.md) —
  Rohdatensicherung der Swisseldex-Originale auf einem Netzwerkspeicher (vorgeschlagen)
* [ADR-0011](ADR-0011-e-mail-versand-der-belege-mit-pdf.md) —
  E-Mail-Versand der Belege mit PDF aus der eingefrorenen Fassung (vorgeschlagen)
* [ADR-0012](ADR-0012-architekturumbau-mehrere-legs-eigenstaendig-datenaufteilung.md) —
  Architekturumbau: mehrere LEGs, eigenständiger Betrieb, Aufteilung der Daten (ersetzt ADR-0008
  teilweise)
* [ADR-0013](ADR-0013-fehlende-viertelstunden-und-freigabe-mit-begruendung.md) —
  Fehlende Viertelstunden werden für die ganze LEG nicht abgerechnet; Freigabe mit Begründung ist
  verrechenbar, Versand nur von Hand
* [ADR-0014](ADR-0014-schema-19-umsetzung.md) —
  Schema 19: Zuordnung mit Zeitraum am Teilnehmer, Preis nur aus dem Vertrag, selbstprüfende
  Migration mit Wartungsmodus
* [ADR-0015](ADR-0015-metering-db-und-freigabesperre.md) —
  Messdaten in metering.db (Schema 20), Freigabesperre mit Revisionszählern, Sicherung beider
  Dateien, Ordnerimport
* [ADR-0016](ADR-0016-verbindungen-und-zugangsdaten-sichern.md) —
  Verbindungen (SMTP, Swisseldex, MQTT) in der Weboberfläche, Rangfolge der Quellen,
  «Zugangsdaten sichern» verschlüsselt mit Passphrase
* [ADR-0017](ADR-0017-mehrere-legs-adresse-auswahl-und-rechte.md) —
  mehrere LEGs in der Oberfläche: LEG in der Adresse, LEG-Auswahl, Seite «LEGs», Rechte pro LEG
* [ADR-0018](ADR-0018-messdaten-und-swisseldex-je-leg.md) —
  Messdaten und Swisseldex-Empfang je LEG: CommunityID über die eigenen Messpunkte, Freigabesperre
  je LEG, ein Swisseldex-Konto je LEG
* [ADR-0019](ADR-0019-e-mail-absender-je-leg.md) —
  E-Mail-Absender je LEG: Standardprofil der Installation, weitere Absenderprofile, Wahl je LEG,
  Absender in jeder Vorschau
* [ADR-0020](ADR-0020-benutzerverwaltung.md) —
  Benutzerverwaltung: Konten mit Startpasswort, Rolle pro LEG, sperren statt löschen, «Nur lesen»
  ohne Formulare
* [ADR-0021](ADR-0021-prognose-aus-metering-db.md) —
  Verbrauchsprognose für Emsomat aus den SDAT-Daten, keine Kopie `meter_readings` mehr
* [ADR-0022](ADR-0022-mqtt-und-emsomat-gehoeren-zur-ersten-leg.md) —
  die MQTT- und Emsomat-Verbindung der Installation gehört zur ersten LEG; eigene Verbindungen
  weiterer LEGs offen
* [ADR-0023](ADR-0023-anmelderegeln-und-aufraeumen.md) —
  «Angemeldet bleiben» höchstens 30 Tage und 7 Tage ohne Nutzung, abschaltbar; tägliches Aufräumen
  der Login-Daten, das Änderungsprotokoll bleibt
* [ADR-0024](ADR-0024-webzugriff-ohne-ingress.md) —
  Bind-Adresse einstellbar (Standard nur dieser Rechner), unverschlüsseltes HTTP nur lokal, über
  Ingress oder von eingetragenen Adressen; strenge Content-Security-Policy für HTML-Seiten
* [ADR-0025](ADR-0025-wiederherstellung-in-der-oberflaeche.md) —
  Wiederherstellung in der Oberfläche anfordern (geprüft, Passwort jedes Mal), ausgeführt beim
  nächsten Start vor allem anderen; Zur-Seite-Legen alles oder nichts
* [ADR-0026](ADR-0026-automatische-sicherung.md) —
  automatische Sicherung täglich ab 02:00, aus nach dem Update; gelöscht werden nur automatische
  Sicherungen über 14, nie von Hand erstellte, nie Messdaten
* [ADR-0027](ADR-0027-linux-dienst-und-docker-neustart.md) —
  Linux-Dienst (systemd) mit eigenem Benutzer und gehärtetem Datenordner; Docker startet nach einem
  Absturz neu (`unless-stopped`)
* [ADR-0028](ADR-0028-sqlite-bleibt-lastmessung.md) —
  SQLite bleibt; Lastmessung mit 1000 Teilnehmern (nur Entwicklungsrechner), Abrechnung 2,4- bis
  3,7-mal schneller, Ziel unter 2 Minuten verfehlt und so akzeptiert
* [ADR-0029](ADR-0029-datenexport.md) —
  Datenexport einer LEG als Excel oder CSV: eingefrorene Werte einer freigegebenen Abrechnung, deren
  Viertelstunden genau aufgehen müssen, oder freier Zeitraum; eigenes Recht, Protokoll
* [ADR-0030](ADR-0030-ein-tag-wird-nur-einmal-verrechnet.md) —
  keine zweite Freigabe und keine Belege für Tage, die schon in einer freigegebenen Abrechnung der LEG
  stecken; stornieren und neu berechnen bleibt der Korrekturweg
* [ADR-0031](ADR-0031-automatik-je-leg.md) —
  Automatik je LEG: ein unabhängiger Schalter pro Schritt (Entwurf, Belege, E-Mail aus/Test/echt),
  Freigabe von Hand; hält sich bei Fehlern, Wiederherstellung und Kopien an; ersetzt ADR-0011 Punkt 3
  für Rechnungen und Gutschriften
* [ADR-0032](ADR-0032-startseite-als-statusseite.md) —
  Startseite als Statusseite (was zu tun ist, was wartet, Monatsabschluss, System); rechnet nichts
  selbst; LEG-Auswahl oben auch mit einer LEG (ersetzt ADR-0017 Punkt 3); Energiekarte erst mit
  gespeicherten Tageswerten
* [ADR-0033](ADR-0033-tagestabelle-der-messdaten.md) —
  Tagestabelle der Messdaten: jeder Tag wird beim Eintreffen der Lieferung einmal gerechnet und in ganzen
  Wh gespeichert; Auswertung und Startseite lesen nur noch; Abrechnung unverändert
* [ADR-0034](ADR-0034-abrechnen-ohne-monatslieferung-mit-begruendung.md) —
  fehlt die Monatslieferung des Netzbetreibers, wird mit den Tageslieferungen abgerechnet und nur mit
  Begründung freigegeben; die Startseite wartet nach dem erwarteten Termin nicht mehr
* [ADR-0035](ADR-0035-pruefpunkte-mit-tagen-freigabe-je-punkt-entwurf-loeschen.md) —
  Prüfpunkte nennen die fehlenden Tage, E31-Kontrolle pro Tag, Freigabe mit Häkchen und Begründung je Punkt;
  verworfene Entwürfe (nie freigegeben) lassen sich löschen; Punkt 4 ersetzt durch ADR-0036
* [ADR-0036](ADR-0036-pruefung-und-freigabe-als-tabelle.md) —
  Prüfung und Freigabe als Tabelle: Prüfpunkte nach Ursache gruppiert, Begründung je Zeile mit «Übernehmen»
  bis zur Freigabe änderbar, harte Punkte ohne Übersteuerung; Vorschau und Abrechnung neu aufgebaut
* [ADR-0037](ADR-0037-e31-rundung-als-hinweis.md) —
  E31-/E66-Abweichung bis 0.001 kWh pro Tag und Fluss ist Rundung (Hinweis), mehr bleibt Prüfpunkt;
  Beispiele im Begründungsfeld
* [ADR-0038](ADR-0038-bankkonto-bestaetigen-ohne-echte-daten-bei-six.md) —
  Bankkonto bestätigen mit Banking-App-Scan und immer mit Passwort; Fehler bleiben auf «Einstellungen»;
  «noch nicht bestätigt» statt «Bankdaten fehlen»; im SIX-Portal nur ein fiktiver Musterzahlteil
* [ADR-0039](ADR-0039-betraege-auf-1-rappen-keine-5-rappen-rundung.md) —
  Beträge bleiben auf 1 Rappen gerundet, keine 5-Rappen-Rundung (Abklärung des Betreibers: Art. 1 WZG,
  bargeldlos keine Pflicht, Art. 19f/19g StromVV ohne Rundungsvorschrift)
* [ADR-0040](ADR-0040-e31-bestaetigt-den-monat.md) —
  Die E31 bestätigt den Monat als plausibilisiert (ersetzt die E66-Monatsregel aus ADR-0034); Rundung je
  Viertelstunde; gleiche Werte aus einer neuen Datei sind keine Änderung; Termin 3. Arbeitstag

## Verbindlichkeit

Ein ADR mit Status **Angenommen** ist eine dauerhafte Leitplanke, keine
Momentaufnahme. Vor einer Änderung an einem Bereich, den ein bestehendes ADR
abdeckt (siehe "Betroffene Dateien" im jeweiligen ADR): das ADR lesen. Eine
Änderung, die einer angenommenen Entscheidung widerspricht, braucht selbst
ein neues ADR mit Verweis ("Ersetzt ADR-XXXX") — keine stillschweigende
Abweichung im Code ohne Dokumentation.
