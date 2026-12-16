# Shareomat — Architektur

Architekturdokumentation nach dem [arc42](https://arc42.de)-Schema (12
Standardabschnitte). Ergänzt `AGENTS.md` (Regeln, *wie* gearbeitet wird)
um die Frage, *was* Shareomat ist und *warum* es so gebaut ist.

Stand: 2026-12-03. Bei grösseren architektonischen Änderungen
mitpflegen (siehe `AGENTS.md`, Grundregel 5).

---

## 1. Einführung und Ziele

### Aufgabenstellung

Shareomat ist eine Abrechnungs-Engine für Schweizer **LEG** (siehe Glossar,
§12): offizielle Messdaten des Netzbetreibers importieren, dessen Aufteilung in
LEG-Energie und Netzbezug übernehmen, daraus nachvollziehbare Abrechnungen und
Belege erzeugen — mit möglichst wenig manuellem Aufwand für kleinere
Gemeinschaften, ohne teure Spezialsoftware. **ZEV** und vZEV sind geplant.

### Qualitätsziele (Top 5, priorisiert)

1. **Korrektheit** der Abrechnungsbeträge — Fehler hier kosten echtes Geld
   echter Teilnehmer. Deshalb: `Decimal` statt `float` in der
   Geldrechnung, harte Prüfungen der offiziellen Aufteilung (Clearing pro
   Viertelstunde, Geldabstimmung), unveränderliche freigegebene Abrechnungsläufe.
2. **Nachvollziehbarkeit** — jede Abrechnung muss im Nachhinein erklärbar
   sein: welche Lieferungen des Netzbetreibers, welcher Tarif, welche Prüfung.
3. **Betreibbarkeit ohne Spezialwissen** — Zielgruppe sind kleine
   Gemeinschaften, nicht IT-Abteilungen. Setup-Assistent statt Absturz bei
   fehlender Konfiguration, verständliche deutsche Fehlermeldungen im
   Web-UI.
4. **Portabilität** — dieselbe Kernanwendung läuft als Home-Assistant-Add-on
   oder komplett eigenständig (Docker/nativ), ohne Verzweigung der
   Business-Logik.
5. **Robustheit gegenüber unsicheren externen Daten** — Netzbetreiber-
   Formate und -Schnittstellen sind teils unvollständig dokumentiert oder
   noch nicht final. Lieber ein klarer Fehler als eine geratene, falsche
   Abrechnung (siehe §8, "Raise, don't guess").

### Stakeholder

| Rolle | Interesse |
|---|---|
| LEG-/ZEV-Betreiber (Admin) | Bedient die Web-Oberfläche, richtet Gemeinschaft/Teilnehmer/Vertrag ein, löst Abrechnungen aus |
| Teilnehmer der Gemeinschaft | Bekommen eine nachvollziehbare Abrechnung, nutzen Shareomat selbst nicht direkt |
| Entwickler (menschlich oder KI) | Erweitert/wartet den Code — siehe `AGENTS.md` für Regeln |
| Home Assistant (optional) | Add-on-Host, Ingress-Reverse-Proxy, MQTT-Gegenstelle |
| Emsomat (optional, separates Projekt) | Konsumiert Shareomats MQTT-Feed für Batterie-/Verbrauchssteuerung |

---

## 2. Randbedingungen

* **Technisch:** Python (Standardbibliothek-lastig, wenige Abhängigkeiten —
  siehe `requirements.txt`), SQLite als einzige Datenbank, kein
  Web-Framework (eigener `BaseHTTPRequestHandler`-basierter Server plus
  Jinja2-Templates), kein Build-Schritt/Frontend-Framework.
* **Organisatorisch:** Solo-Projekt, in der Freizeit entwickelt (siehe
  README) — Entscheidungen müssen auch nach Wochen ohne Kontext
  nachvollziehbar sein (→ `AGENTS.md`, Code-Stil).
  Der eigenständige Betrieb ohne Home Assistant ist umgesetzt, aber **noch
  nicht vollständig durchgespielt** (README, «Stand der Entwicklung»).
* **Regulatorisch:** Schweizer Energierecht (StromVG/StromVV) definiert
  LEG/ZEV, HT/NT-Konzepte, Verteilnetzbetreiber-Pflichten. Shareomat bildet
  das ab, erfindet aber keine eigenen Interpretationen davon, wo eine
  offizielle Quelle fehlt (`AGENTS.md`, Grundregel 2).
* **Deployment-Randbedingung Home Assistant:** Läuft die Anwendung hinter
  HA Ingress, muss jede URL mit dem `X-Ingress-Path`-Header präfixiert
  werden (`shareomat/web/navigation.py:url_for()`) — ein einzelner
  Codepfad bedient beide Betriebsarten.

---

## 3. Kontextabgrenzung

### Fachlicher Kontext

```text
Netzbetreiber (VNB)
   │  offizielle Messdaten SDAT-CH (E66 mit LEG-Aufteilung, E31)
   │  über den Swisseldex Datahub
   ▼
┌─────────────────────────────────────────────┐
│                  Shareomat                   │
│                                               │
│  Empfang → Prüfung/Import → Abrechnung       │
│  (Aufteilung des Netzbetreibers) → Belege    │
└─────────────────────────────────────────────┘
   │                              │
   │ Web-UI (Browser)             │ optional: MQTT
   ▼                              ▼
LEG-/ZEV-Betreiber          Home Assistant / Emsomat
(Gemeinschaft, Vertrag,     (Status, Referenzpreise,
 Teilnehmer, Abrechnung)     lokale Historie, Prognose)
```

Zusätzlich, auf Abruf statt automatisch (Seite "Externe Daten"):

```text
Shareomat ──► ElCom (LINDAS SPARQL)   Tarifvergleich pro Gemeinde
Shareomat ──► BFE (opendata.swiss)    amtlicher PV-Referenzmarktpreis (nur Anzeige, nicht Abrechnung)
Shareomat ──► SNB (data.snb.ch)       EUR/CHF-Wechselkurs
Shareomat ──► ENTSO-E                 Day-Ahead-Preise (Prognose/Dashboard, nicht Abrechnung)
Shareomat ──► EBL (geplant, blockiert) LEG-Service-Tarife / SDAT-CH-Messdaten
```

Keiner dieser Werte fliesst in die Abrechnung: Sie rechnet nur mit den Preisen
aus dem Vertrag. Es sind Vergleichs- bzw. Prognosedaten (siehe README, "External
data sources").

### Technischer Kontext

* **Eingang (SX-1):** SDAT-Dateien aus dem FTPES-Postfach beim Swisseldex
  Datahub landen im Empfangsarchiv (`<state>/swisseldex/received/`).
  Danach prüft der Import (SX-2) die Dateien und legt die offiziellen
  E66/E31-Zeitreihen dieser LEG in `sdat_documents`/`sdat_series` ab. Die
  Abrechnung rechnet mit der Zuteilung des Netzbetreibers, ohne selbst zu
  verteilen (ADR-0008). Das ist seit 0.6.34 der einzige Eingang für
  Messdaten: Inbox, Upload, E-Mail- und Share-Import sind entfernt (ADR-0012).
* **Ausgang:** Web-UI (Abrechnungen, Belege als PDF), optional MQTT-Topics
  unter `{prefix}/...` (Engine-Status, Live-Werte; siehe
  `docs/emsomat-integration.md`).
* **Zugangsdaten:** nie in der Datenbank, nie in der Sicherung (ADR-0012 Punkt 10).
  `shareomat/config.py` lädt in fester Rangfolge Konfigurationsdatei, Geheimnisdatei
  (`secrets.yaml`, unter Linux nur für Shareomat lesbar) und Umgebungsvariablen
  `SHAREOMAT_…`; der in der Weboberfläche eingegebene ENTSO-E-Token liegt im
  Geheimnisspeicher `data/secrets.json` (`shareomat/secret_store.py`). Kein Geheimnis
  erscheint in einer `repr`, im Protokoll oder auf einer Seite.
* **Persistenz:** `data/shareomat.db` (SQLite, Stammdaten + Betriebs­daten),
  `data/live.db` (letzte Live-Werte, ADR-0007), `data/coordinator.db`
  (Lastprognose und Day-Ahead-Preise für Emsomat, siehe §8),
  `config/leg_config.yaml` (technische Laufzeit-Konfiguration, nicht in
  Git).

---

## 4. Lösungsstrategie

* **Vier Schichten** (`web → database → core → models`, siehe §5) mit
  klarer Abhängigkeitsrichtung — keine Schicht greift "nach oben".
* **Zwei getrennte Konfigurationsquellen**: technische Laufzeit-Einstellungen
  (`RuntimeConfig`, aus YAML/Add-on-Optionen — Pfade, MQTT, Swisseldex,
  Sparkplug, Web-Port) versus fachliche Stammdaten/Einstellungen (SQLite —
  Gemeinschaft, Teilnehmer, Messpunkte, Vertrag, Betriebs-Settings).
  Zusammengeführt bei jeder Berechnung durch `config_builder.build_leg_config()`,
  damit Änderungen im Web-UI ohne Neustart wirken.
* **Ein gemeinsames internes Datenmodell** (`IntervalReading`, `MatchResult`)
  zwischen Rohformat und Abrechnung. Heute gibt es nur SDAT-CH-2025 (siehe
  `docs/sdat_leg_import.md`); ein späterer Importadapter bekommt ein eigenes
  Modul unter `core/pipeline/raw/`, keinen Sonderfall in der Abrechnungslogik
  (ADR-0002).
* **"Raise, don't guess"** bei jedem extern vorgegebenen, aber nicht
  gesichert bekannten Format oder Regelwerk (SDAT-CH-XML-Struktur,
  EBL-API) — ein klarer, erklärender Fehler statt eine stillschweigend
  falsche Abrechnung.
* **Additive-only SQL-Migrationen** — eine bestehende Installation muss
  beim Update ohne manuellen Eingriff weiterlaufen.
* **Unveränderliche freigegebene Abrechnungsläufe** — Korrektur nur über
  einen neuen Status-Übergang (`cancelled`), nie Überschreiben. Gelöscht
  werden darf nur ein verworfener Entwurf, der nie freigegeben war (ADR-0035).
* **Degradation statt Absturz** — fehlende/kaputte Konfiguration zeigt eine
  Fehlermeldung im Web-UI (`_serve_degraded`) statt den Container sterben
  zu lassen; eine leere Datenbank zeigt den Setup-Assistenten statt eines
  Crashes (`IncompleteConfigError`).

---

## 5. Bausteinsicht

### Ebene 1 — Schichten

```text
shareomat/web/          Admin-Weboberfläche (dünne Handler, rendert Templates)
        │  liest/schreibt über
        ▼
shareomat/database/     SQLite-Persistenz, ein Modul pro Entität
        │  liefert Domänen-Objekte an
        ▼
shareomat/core/         Business-Logik: collector → pipeline, delivery, payments
        │  arbeitet auf
        ▼
shareomat/models/       Reine Dataclasses, keine I/O, keine Business-Logik
```

Dazu, quer zu den vier Schichten:

* `shareomat/config.py` — `RuntimeConfig`/`LegConfig`, siehe §4.
* `shareomat/leg_const.py` — projektweite Konstanten (einzige Quelle für
  String-Literale, die in mehr als einem Modul vorkommen).
* `shareomat/external_data/` — On-Demand-Abrufe externer Referenzdaten
  (ElCom, BFE, SNB/via `market_forecast.py`, EBL-Platzhalter).
* `shareomat/ha/` — MQTT-Client-Lifecycle, Home-Assistant-Discovery,
  Entity-Definitionen, Live-Energie-Sensoren (`live_sensors.py`).
* `shareomat/live/` — Live-Energie-Ebene (ADR-0007). Wird nur von `main.py`
  geladen, die Abrechnung kennt sie nicht.
* `shareomat/sparkplug/` — lokaler Sparkplug-Kanal zu Emsomat und WAN
  (ADR-0004, ADR-0005), `coordinator_store.py` für `coordinator.db`.

### Ebene 2 — Module je Schicht

```text
core/
  collector/                Dateneingang
    swisseldex_ftpes.py       FTPES-Client für das Swisseldex-Postfach (nur lesen)
    swisseldex_receiver.py    Swisseldex-Empfang → Rohdatensicherung → Empfangsarchiv
    raw_backup.py             Rohdatensicherung: Originale einmalig, geprüft auf Netzwerkspeicher (ADR-0010)
    sdat_import.py            Import empfangener SDAT-Dateien (SX-2)
  pipeline/                  Abrechnungsverarbeitung
    official_allocation.py     Offizielle Zuteilung übernehmen, nicht verteilen (ADR-0008)
    leg_billing.py             Perioden-Aggregation & Kostenberechnung
    raw/                        Ein Modul pro externem Rohformat
      sdat_ch.py                  SDAT-CH-2025 E31/E66 (VSE-XSDs, siehe docs/sdat_leg_import.md)
  delivery/                  Zustellung an Teilnehmer (ADR-0011)
    pdf.py                    PDF aus der eingefrorenen Druckseite (WeasyPrint, ohne externe Zugriffe)
    mail.py                   SMTP-Versand, nur verschlüsselt, ein Empfänger
    document_mail.py          Beleg, Stornobeleg, Mahnung senden und protokollieren
    welcome_mail.py           Willkommens-E-Mail mit Vertragspaket; Erklärung danach «ausgestellt»
    notice_mail.py            Vertragsmitteilung per E-Mail (Vertrag als PDF) oder als Brief; erst danach eingetragen

database/                   SQLite, Quelle der Wahrheit für Stammdaten
  schema.py                    Tabellen von Schema 19 (ADR-0012, ADR-0014), additive Spalten danach
  sqlite.py                    Verbindung, Anlegen des Schemas, Start der Migration
  migration19/                 Selbstprüfende Migration von Schema 18: Kopie, Wertvergleich, Bericht,
                               Umschalten oder Wartungsmodus (web/maintenance.py); Ziel eingefroren
  migration20.py               Schema 19 → 20: SDAT-Daten nach metering.db, ebenso selbstprüfend
  metering.py                  metering.db: SDAT-Lieferungen wie geliefert, Revisionszähler, Referenzprüfung,
                               Tagestabelle mit Auftragsliste (ADR-0033)
  setting_keys.py / setting_store.py
                               Bekannte Einstellungen und wo sie liegen (Installation oder LEG)
  meter_assignments.py         Messpunkt → Teilnehmer mit Zeitraum (Mieter-, Eigentümerwechsel)
  live_sources.py              Zuordnung der Live-Messquellen (ADR-0007)
  sdat_store.py                Offizielle SDAT-Zeitreihen und ihre Versionen (ADR-0008)
  sdat_day_values.py           Tagestabelle: jeder Tag einmal beim Eintreffen gerechnet, Hintergrund-Thread
                               (ADR-0033)
  sdat_analysis.py             Auswertung der E66-Daten, nur lesend: Summen je Messpunkt und Zeitraum
                               (aus der Tagestabelle, ADR-0033), Werte je Viertelstunde mit Lücken,
                               Herkunft eines Werts (Seiten
                               «Summen & Auswertung» und «Messwerte», web/pages/energy_analysis.py)
  community.py / participants.py / meters.py / settings.py
  tariffs.py                   LEG-Preis eines Tages aus der Vertragsversion in Kraft (keine Tariftabelle mehr)
  contract_versions.py         Versionierte Vertragskonditionen (draft/publish/withdraw/end)
  contract_settings.py         Vorbelegung für einen neuen Vertragsentwurf
  memberships.py               Mitgliedschaften: Beitritt, Austritt, EBL-Meldung/-Bestätigung (ADR-0009)
  participant_contract.py      Pro Vertragsversion: Erklärung, Unterschrift, Mitteilung, Zustimmung;
                               Korrekturen und Sammelaktionen mit denselben Regeln
  participant_checklist.py     Checkliste pro Teilnehmer, nur lesend (Abrechnung über billing_eligibility)
  backup.py                    «Sicherung erstellen» (Einstellungen): geprüfte ZIP-Kopie
  email_templates.py           E-Mail-Vorlagen (Willkommen, Rechnung, Gutschrift, Stornobeleg, Mahnung) in der settings-Tabelle
  participant_documents.py     Dokumente pro Teilnehmer, nur lesend (EBL-Meldung Eintritt in die LEG)
  config_builder.py            RuntimeConfig + SQLite → LegConfig
  billing.py                   Interaktiver Abrechnungs-Workflow (Ausnahme: enthält Kernlogik, siehe Docstring dort)
  yaml_import.py               Einmaliger Import aus einer vorbestehenden leg_config.yaml

models/                     Domänen-Dataclasses
  community.py / participant.py / meter.py / tariff.py / settings.py
  contract.py                  ContractVersion / ContractSettings
  membership.py                Membership (ADR-0009)
  meter_data.py                IntervalReading (EnergySlot/ImportFile: Reste des CSV-Wegs, Aufräumen mit Schema 19)
  billing.py                    MatchResult / BillingRecord
  billing_workflow.py           BillingRun / BillingPreview / BillingSourceFile
  external_data.py              DataImportRecord

web/                         Admin-Weboberfläche (hinter HA Ingress oder eigenständig)
  server.py                     HTTP-Server, Routing, Upload/Download, CSRF
  state.py                      Geteilter Engine-/Web-Zustand
  navigation.py                 Sidebar-Struktur + URL-Generierung (Ingress-fest)
  pages/                        Ein Modul pro Seite (dashboard, participants, ...)
  templates/                    Jinja2-Templates
```

Ausserdem, seit dem Architekturumbau (ADR-0012 bis ADR-0031):

```text
core/export/                 Datenexport als Excel oder CSV (ADR-0029)
core/payments/               Schweizer QR-Rechnung
security/                    Passwörter (Argon2id), Rechte und Rollen je LEG (ADR-0017, ADR-0020)
leg_context.py               Welche LEG eine Anfrage oder Aufgabe betrifft (ADR-0017)
database/auth.py / audit.py  Benutzer, Sitzungen, Änderungsprotokoll
database/invoicing.py        Belege, Zahlungen, Auszahlungen, Mahnungen, Storno
database/automation.py       Automatik je LEG, ausgeführt von automation_job.py (ADR-0031)
database/auto_backup.py      Automatische Sicherung, ausgeführt von backup_job.py (ADR-0026)
restore.py                   Sicherung wiederherstellen (ADR-0025)
secret_store.py / credentials_file.py
                             Zugangsdaten, nie in der Datenbank (ADR-0012)
```

### Seiten der Web-Oberfläche

Hauptmenü nach Aufgaben gruppiert (seit 0.6.19, `web/navigation.py` `NAV_GROUPS`): Gruppen oben als
Tabs (auf dem Handy als Leiste unten), die Seiten der offenen Gruppe in der Seitenleiste.

```text
Start              — Übersicht
LEG-Verwaltung     — Checkliste, Gemeinschaft, Teilnehmer, Messpunkte, Vertrag, Tarife
Energie & Analyse  — Messdaten · Analyse: Summen & Auswertung, Messwerte
                     · Live-Energie: Übersicht, Messquellen, Diagnose (ADR-0007)
Abrechnung         — Abrechnungen, Rechnungen, Automatik, Datenexport
Dokumente          — Meldungen & Mitteilungen, E-Mail-Vorlagen
System             — Einstellungen, Verbindungen, LEGs, Benutzer, Externe Daten,
                     Apps & Integrationen
```

«Automatik» ist die Kontrollseite mit einem Schalter je Schritt (ADR-0031). «Berichte», «Analyse → Übersicht»,
Upload und «Jetzt ausführen» gehörten zum CSV-Weg und sind seit 0.6.34 entfernt.

"Apps & Integrationen" (`web/pages/apps.py`) zeigt Emsomat an: installiert
ja/nein und Version (liest `custom_components/emsomat/manifest.json` im
HA-Konfigurationsordner, `ha/emsomat_install.py`), online/offline über den
lokalen Sparkplug-Kanal (`SparkplugHost.emsomat_online`). Die Seite liest
nur und verlinkt auf HACS bzw. Home Assistant. Installiert und aktualisiert
wird Emsomat weiter über HACS, die Geräte verwaltet Emsomat selbst.

---

## 6. Laufzeitsicht

### Szenario: offizielle Messdaten kommen an (seit 0.6.34 der einzige Weg)

Bis 0.6.33 gab es einen automatischen Abrechnungslauf über CSV-Dateien aus der
Inbox (Start, Cron, Datei-Watcher, E-Mail-/Share-Import, MQTT `run_once`,
«Jetzt ausführen»). Er ist mit ADR-0012 entfernt. Im Hintergrund arbeitet nur
noch die Automatik, wenn sie eingeschaltet ist (ADR-0031); die Freigabe bleibt
von Hand.

```text
1. Swisseldex-Empfänger holt neue Dateien (Zeitplan unter «Externe Daten»
   oder «Jetzt synchronisieren»), Rohdatensicherung zuerst (ADR-0010)
2. Import (SX-2): Empfänger, Gemeinschaft, Messpunkte und Struktur prüfen,
   E66/E31-Zeitreihen ablegen — eine Datei ganz oder gar nicht
3. Betrifft die neue Lieferung einen freigegebenen Zeitraum: nur ein Hinweis
   auf der Übersicht, der Lauf bleibt unverändert (ADR-0001)
4. Abrechnung unter «Abrechnungen» (Szenario unten), auf Wunsch erstellt die
   Automatik den Entwurf
```

### Szenario: Prognose und Preise an Emsomat (seit 0.6.33)

Prognose, Preisabruf und LEG-Daten für Emsomat haben einen eigenen Takt
(`main._coordinator_clock`, ADR-0012). Sie hängen nicht mehr am Ende eines
Abrechnungslaufs (B27).

```text
alle 5 s prüfen: Ist Emsomat online?
  ├─ gerade online gekommen          → sofort senden
  ├─ online, letzte Sendung ≥ 15 min → senden
  └─ offline                         → nichts
senden = LegConfig frisch bauen, dann Prognose, Exportpreis und NCMD
         im Coordinator-Thread (_start_coordinator_tasks)
```

* Es läuft höchstens ein Coordinator-Thread. Ein zweiter Auslöser wird
  übersprungen.
* Der frühere Auslöser am Ende des CSV-Laufs ist mit diesem in 0.6.34
  entfallen.
* Live-Werte haben keinen Takt. Sie gehen ereignisgesteuert an Emsomat
  (WAN-Downlink → ParticipantRelay → Emsomat).
* Der Engine-Status (`shareomat/status`) ist ab dem Start «ok». Nach einem
  MQTT-Reconnect sendet Shareomat den letzten Status erneut, nicht mehr
  «starting».

### Szenario: Vertragsänderung wirkt auf die nächste Berechnung

```text
Admin ändert/publiziert einen Vertrag im Web-UI
        │
        ▼
contract_versions.publish_version() — neue Tarif-Version, draft → published
        │
        ▼
Nächste Vorschau unter «Abrechnungen»: der Tarif jedes Tages wird frisch
aus SQLite gelesen
```

Kein Neustart nötig.

### Szenario: Programmende

SIGTERM (Home Assistant stoppt das Add-on) und Ctrl+C lösen denselben Ablauf aus.
`main.py` stoppt genau das, was gestartet wurde, jeweils einmal und in umgekehrter
Reihenfolge: Swisseldex-Empfänger, Webserver (nimmt nichts Neues an, laufende
Anfragen wie eine Freigabe dürfen fertig werden, höchstens 15 s), Coordinator
(5 s), Sparkplug, Live-Ebene, MQTT. Das Add-on hat dafür 30 s
(`timeout` in `ha_addon/config.yaml`, Vorgabe von Home Assistant: 10 s),
Docker Compose ebenso. Was bei Fristablauf noch läuft, endet mit dem Prozess;
SQLite verwirft dann die offene Transaktion.

### Szenario: interaktive Abrechnung für eine frei gewählte Periode

`shareomat/database/billing.py` liest die offiziellen Werte der Periode aus
`sdat_series` (für jeden Wert die zuletzt gelieferte gültige Fassung), prüft
Monatsversand (E31), Vollständigkeit, Clearing und Geldabstimmung und zeigt eine
Vorschau. Eine Viertelstunde, in der ein Wert des Netzbetreibers fehlt, wird für
die ganze LEG nicht abgerechnet; freigeben lässt sich das nur mit Begründung, und
auch ein solcher Lauf ist verrechenbar (ADR-0013). Ein Entwurf wird gespeichert und erst nach erneuter Berechnung
freigegeben; haben sich Werte oder Prüfpunkte geändert, wird die Freigabe
verweigert (ADR-0040).

---

## 7. Verteilungssicht

### Variante A — Home-Assistant-Add-on (im Einsatz)

```text
Home Assistant Host
  └── Docker-Container (aus ha_addon/, Multi-Arch-Image)
        ├── main.py (Python-Prozess)
        ├── data/ (Volume: state, shareomat.db, metering.db, live.db, coordinator.db)
        └── Web-UI erreichbar über HA Ingress (Pfad-Präfix aus X-Ingress-Path)
  MQTT-Broker (z. B. Home Assistant Mosquitto Add-on) ── optional
```

`ha_addon/` ist **keine separate Codebasis**, sondern eine abgeglichene Kopie von
`shareomat/` + `main.py` (Docker-Build-Kontext für Home Assistant). Vor dem Commit
abgleichen mit `python tools/prepare_addon.py`, prüfen mit `--check`.

Die HA Entity Bridge ist ein eigenständiges System. Sie übernimmt ausgewählte
Entities aus HA Main und verwaltet ihre Topics, Profile und ACL-Vorlagen selbst:
Shareomat → HA Main → HA Entity Bridge → HA Second.

Die versionierten Diagramme (`docs/Architektur/Diagramm/`) zeigen den Stand vor
Live-Energie.

### Variante B — Standalone (Docker Compose oder nativ)

```text
Beliebiger Host
  └── docker compose (docker-compose.yml) oder nativer Python-Prozess
        ├── main.py
        ├── config/leg_config.yaml (lokal, nicht in Git)
        └── data/ (lokales Verzeichnis statt Named Volume)
  Web-UI erreichbar direkt unter http://localhost:8099 (kein Ingress-Präfix)
```

Gleicher Kern-Code wie Variante A — der einzige Unterschied ist das Fehlen
des `X-Ingress-Path`-Headers, was `navigation.py:url_for()` auf den
Kein-Präfix-Zweig umschalten lässt. Noch nicht vollständig durchgespielt
(siehe §11). Als Linux-Dienst: ADR-0027.

---

## 8. Querschnittliche Konzepte

* **Konfigurationstrennung** RuntimeConfig (YAML/Add-on-Optionen) vs.
  SQLite (Stammdaten/Settings) — siehe §4.
* **Rohformat-Normalisierung** über `core/pipeline/raw/` — siehe §4.
* **"Raise, don't guess"** bei unsicheren externen Formaten/Regeln — siehe
  §4, Beispiele: `external_data/ebl.py`, `core/pipeline/raw/sdat_ch.py`.
* **Additive SQL-Migrationen** (`database/schema.py:COLUMN_ADDITIONS`) —
  siehe §4. Der Umbau auf Schema 19 war die bewusste Ausnahme (ADR-0014).
* **Unveränderliche freigegebene Abrechnungsläufe** (`database/billing.py`)
  — siehe §4.
* **Fehlerbehandlung / Degradation:**
  * Fehlende/kaputte technische Konfiguration → `_serve_degraded()` zeigt
    eine Warnung im Web-UI statt den Prozess abstürzen zu lassen.
  * Fehlende Stammdaten (frische Installation) → `IncompleteConfigError`
    → Setup-Assistent, kein harter Fehler.
  * `do_GET`/`do_POST` in `web/server.py` fangen grundsätzlich jede
    unerwartete Exception ab und liefern immer eine Antwort — ein
    konkreter früherer Vorfall (unbehandelte `KeyError` → 502 ohne
    Antwort) hat das erzwungen (siehe `TODO.md`).
  * Nebenläufigkeitsschutz: Freigabe, Stornierung und Belege laufen in
    eigenen SQLite-Transaktionen; eine Freigabe rechnet neu und verweigert,
    wenn sich die Datenbank dazwischen geändert hat (`PRAGMA data_version`).
* **Geldbeträge:** immer `Decimal`, nie direkt aus `float` konstruiert
  (`Decimal(str(round(value, 4)))`-Muster, siehe `database/billing.py`).
* **Audit-Trail externer Abrufe:** jeder Abruf von ElCom/BFE/SNB/ENTSO-E/EBL
  wird in `data_imports` protokolliert (was, wann, Erfolg/Misserfolg) —
  siehe `database/data_imports.py`.
* **Sprachkonvention:** Code/Kommentare/Logs Englisch, Doku/UI Deutsch —
  siehe `AGENTS.md`.

---

## Datenhaltung: drei getrennte SQLite-Dateien

`shareomat.db` bleibt allein für Stammdaten, offizielle Messdaten und Abrechnung
massgebend. Die Rechnungsfreigabe bricht ab, wenn sich die Datei während ihrer
Prüfung ändert (`PRAGMA data_version`), auch durch eine fachlich unbeteiligte
Tabelle. Darum liegen Coordinator-Daten in `coordinator.db` und Live-Werte in
`live.db`. Beide lassen sich neu erzeugen, ein Fehler dort stoppt die Abrechnung nicht.

---

## 9. Architekturentscheidungen

Siehe `docs/decisions/` für die vollständige Liste mit Kontext/Begründung/
Konsequenzen. Aktuell:

* ADR-0001 — Freigegebene Abrechnungsläufe sind unveränderlich.
* ADR-0002 — Rohformat-Parser normalisieren auf ein gemeinsames internes Modell.
* ADR-0003 — "Raise, don't guess" bei unverifizierten externen Datenformaten.
* ADR-0004 — MQTT 5.0 + Sparkplug B 3.0 für die lokale Emsomat↔Shareomat-Kommunikation
  (MQTT-Version ersetzt durch ADR-0006).
* ADR-0005 — Cross-House-Kommunikation über zentralen Sparkplug-B-Relay.
* ADR-0006 — MQTT 3.1.1 statt 5.0 für die Sparkplug-B-Kommunikation.
* ADR-0007 — Live-Energie-Ebene und Teilnehmerportal.
* ADR-0008 — Offizielle SDAT-Zuteilung als zweiter Abrechnungsweg (vorgeschlagen).
* ADR-0009 — Mitgliedschaft getrennt von der Vertragsversion (Schema 18).
* ADR-0010 — Rohdatensicherung der Swisseldex-Originale auf einem Netzwerkspeicher (vorgeschlagen).
* ADR-0011 — E-Mail-Versand der Belege mit PDF aus der eingefrorenen Fassung (vorgeschlagen).
* ADR-0012 — Architekturumbau: mehrere LEGs, eigenständiger Betrieb, Aufteilung der Daten.
* ADR-0013 — Fehlende Viertelstunden und Freigabe mit Begründung.
* ADR-0014 — Schema 19: Zuordnung mit Zeitraum, Preis nur aus dem Vertrag, selbstprüfende Migration.
* ADR-0015 — metering.db, Freigabesperre mit Revisionszählern, Sicherung beider Dateien.
* ADR-0016 — Verbindungen in der Weboberfläche, «Zugangsdaten sichern».
* ADR-0017 bis ADR-0039: siehe Liste in `docs/decisions/README.md`.

Angenommene ADRs sind dauerhafte Leitplanken für künftige Änderungen, nicht
nur historische Notizen — siehe `docs/decisions/README.md`, "Verbindlichkeit".

---

## 10. Qualitätsanforderungen

Kurzer Qualitätsbaum (Details/Priorisierung siehe §1):

```text
Korrektheit
  ├── Decimal statt float in der Geldrechnung
  ├── Clearing pro Viertelstunde und exakte Geldabstimmung (B28)
  └── Unveränderliche freigegebene Abrechnungsläufe

Nachvollziehbarkeit
  ├── Audit-Trail externer Abrufe (data_imports)
  ├── Lieferungen pro Abrechnungslauf referenziert (billing_sources)
  └── Originale der SDAT-Lieferungen unverändert aufbewahrt (ADR-0010)

Robustheit
  ├── Degradation statt Absturz (_serve_degraded, IncompleteConfigError)
  ├── Lauf-Lock gegen Nebenläufigkeit
  └── Web-Server fängt jede unerwartete Exception ab

Portabilität
  └── Ein Kern-Code für HA-Add-on und Standalone
```

---

## 11. Risiken und technische Schulden

Laufend gepflegt in `TODO.md` (nicht in Git, lokal) — hier die
architektur-relevanten Punkte, Stand 2026-12-03:

* **Eigenständiger Betrieb** (Docker, nativ, Linux-Dienst) ist umgesetzt, aber
  **noch nicht vollständig durchgespielt**.
* **Keine automatischen Browser-Tests** der Weboberfläche: `pytest` prüft die
  Seiten über echte HTTP-Anfragen, bedient wird sie von Hand.
* **Monatsversand des Netzbetreibers:** Die E31 weist den Monat als plausibilisiert aus
  (ADR-0040). Offen ist, wie der Netzbetreiber spätere Korrekturen kennzeichnet
  (`docs/sdat_leg_import.md`, Abschnitt 8).
* **EBL-Tarife** über den LEG-Service (`external_data/ebl.py`) sind ein Platzhalter,
  der einen klaren Fehler wirft.
* **`supplier_tariffs`-Tabelle** existiert im Schema, wird von nichts
  befüllt (wartet auf EBL) und hat keine eigene Verwaltungsseite.
* **Live-Energie** ist mit automatischen Tests geprüft. Realtests mit Broker,
  Home Assistant, WAN und Add-on sowie die Audit-Befunde AUD-02, AUD-03, AUD-04
  und AUD-07 sind offen (`docs/Live-Energie-Arbeitsliste.md`).

---

## 12. Glossar

| Begriff | Bedeutung |
|---|---|
| **LEG** | Lokale Elektrizitätsgemeinschaft (Schweizer Recht) |
| **ZEV** | Zusammenschluss zum Eigenverbrauch (Schweizer Recht, historisch vor LEG) |
| **VNB** | Verteilnetzbetreiber (z. B. EBL) |
| **EIC** | Energy Identification Code — eindeutige Akteurs-/Objekt-ID im europäischen Energiedatenaustausch |
| **CEM** | Community Energy Manager — SDAT-Rolle für den LEG-Vertreter im Datenaustausch |
| **HT/NT** | Hochtarif/Niedertarif — zeitabhängige Tarifzonen |
| **Prosumer** | Teilnehmer mit gleichzeitigem Export (Produktion) und Import (Verbrauch) |
| **Slot** | 15-Minuten-Messintervall — die kleinste Zeiteinheit im gesamten Modell |
| **Mangel / Überschuss / Ausgeglichen** | Verhältnis von lokaler Produktion zu Verbrauch in einem Slot (`tests/test_official_billing_scenarios.py`) |
| **IntervalReading** | Ein Messwert (ein Meter, ein Slot, eine Richtung) — internes Modell zwischen Rohformat und Abrechnung |
| **BillingRun** | Ein Abrechnungslauf für eine Periode — draft/released/cancelled, released ist unveränderlich |
| **SDAT** | Standardisierter Schweizer Messdatenaustausch (VSE) — siehe `docs/sdat_leg_import.md` |
| **E31 / E66** | SDAT-Nachrichtentypen: E31 = aggregierte LEG-Daten, E66 = Messdaten je Teilnehmer |
| **Mitgliedschaft** | Zeitraum eines Teilnehmers in der LEG (Beitritt bis Austritt) mit EBL-Meldung und -Bestätigung; ein Wiedereintritt ist eine neue Mitgliedschaft (ADR-0009) |
| **Mitteilung / Zustimmung** | Mitteilung = Teilnehmer wurde über eine Vertragsversion informiert; Zustimmung = ausdrückliches Einverständnis, nur nötig bei Versionen «mit Zustimmung aller». Eine Mitteilung ist nie eine Zustimmung |
| **E-Mail-Vorlage** | VERWALTUNG → E-Mail-Vorlagen: Betreff und Text einer E-Mail an Teilnehmer, nur Text mit festen {platzhaltern} (kein Template-Code). Der Versand auf Knopfdruck (`core.delivery`, ADR-0011) füllt sie mit `core.email_templates.fill_template` |
| **Checkliste** | VERWALTUNG → Checkliste: zeigt pro Teilnehmer, was erledigt ist, was fehlt und worauf gewartet wird; speichert selbst nichts |
| **Vertrag** | Der öffentliche LEG-Mustervertrag inkl. Preisen — Quelle der Wahrheit für Tarife, nicht die Tarife-Seite (dort stehen nur Vergleichsprodukte) |
