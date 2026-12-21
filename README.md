# Shareomat

> **Closed Beta, im Einsatz mit einer echten LEG.** Der erste Monat ist
> abgerechnet. Eine allgemeine Produktionsfreigabe gibt es noch nicht.
>
> **Keine Gewähr für Rechnungen:** Jede Rechnung, Gutschrift und Zahlung ist
> vor dem Versand bzw. der Auszahlung vom Benutzer selbst zu prüfen. Siehe
> [Haftungsausschluss](#haftungsausschluss).

Hallo

Shareomat ist eine Abrechnungssoftware für Schweizer LEG (lokale Elektrizitätsgemeinschaften). Sie deckt den ganzen Weg ab: von den offiziellen Messdaten des Netzbetreibers über Vertrag und Monatsabrechnung bis zur Rechnung mit Schweizer QR-Zahlteil. Eine echte LEG rechnet bereits damit ab: Im Dezember 2026 gingen die ersten Rechnungen direkt aus Shareomat per E-Mail hinaus. ZEV und vZEV sind geplant, werden aber noch nicht unterstützt.

Die Idee entstand, weil ich keine wirklich schlanke Lösung gefunden habe, die sich auf das Wesentliche konzentriert: die Messdaten des Netzbetreibers automatisch übernehmen und daraus nachvollziehbare Abrechnungen erstellen. Daraus ist inzwischen eine vollständige Anwendung geworden, die ich in meiner Freizeit weiterentwickle.

Das Ziel: Kleinere Gemeinschaften sollen ihre Energieabrechnung mit wenig Handarbeit erledigen können, ohne teure Spezialsoftware.

Shareomat läuft **als Home-Assistant-Add-on** oder **eigenständig mit Docker und eigener Weboberfläche**, ganz ohne Home Assistant. Es ist in beiden Fällen dieselbe Anwendung.

## Was Shareomat kann

| Bereich | Funktion |
|---|---|
| **Messdaten** | Offizielle SDAT-Lieferungen (E66, E31) vom Swisseldex Datahub abholen, prüfen und unverändert aufbewahren; Originale zusätzlich auf einen Netzwerkspeicher sichern |
| **LEG-Verwaltung** | Gemeinschaft, Teilnehmer, Messpunkte, Mitgliedschaften, Checkliste; mehrere LEG in einer Installation |
| **Vertrag** | LEG-Vertrag mit Versionen, Preisen und Ankündigungsfristen; Beitrittserklärungen und Mitteilungen |
| **Abrechnung** | Monatsabrechnung prüfen und freigeben. Eine freigegebene Abrechnung wird nie verändert, ein Tag wird nie doppelt abgerechnet |
| **Belege** | Rechnungen und Gutschriften mit Schweizer QR-Zahlteil, Stornobelege, Mahnungen; Versand per E-Mail oder Papier |
| **Zahlungen** | Zahlungseingänge erfassen, Produzenten nur so weit auszahlen, wie Zahlungen eingegangen sind. Shareomat erteilt nie einen Bankauftrag |
| **Automatik** | Je Schritt ein Schalter: Abrechnung erstellen, Rechnungen erstellen, E-Mail versenden. Die Freigabe bleibt von Hand |
| **Auswertung** | Summen und Viertelstundenwerte je Messpunkt, Datenexport als Excel oder CSV |
| **Sicherheit** | Login, Benutzer mit Rollen je LEG, Änderungsprotokoll, Sicherung und Wiederherstellung |
| **Anbindung** | MQTT und Home Assistant Discovery, Live-Werte, [Emsomat](#emsomat-optional) (alles optional) |

## So sieht es aus

Alle Bilder zeigen eine erfundene LEG mit erfundenen Namen, Messwerten und Beträgen.

| Übersicht mit Monatsabschluss | Abrechnung |
|---|---|
| ![Übersicht](docs/bilder/uebersicht.png) | ![Abrechnung](docs/bilder/abrechnung.png) |
| **Rechnungen und Monatsabschluss** | **Auswertung der Messdaten** |
| ![Rechnungen](docs/bilder/rechnungen.png) | ![Auswertung](docs/bilder/auswertung.png) |
| **Checkliste der Teilnehmer** | **Automatik** |
| ![Checkliste](docs/bilder/checkliste.png) | ![Automatik](docs/bilder/automatik.png) |

<details>
<summary>Beispiel einer Rechnung mit QR-Zahlteil</summary>

![QR-Rechnung](docs/bilder/qr-rechnung.png)

</details>

## Stand der Entwicklung

Rund 2000 automatische Tests und 40 begründete
[Architekturentscheide](docs/decisions/README.md) sichern die Entwicklung ab. Die
ersten echten Messdaten wurden mit einem unabhängigen Programm nachgerechnet; die
Summen stimmen mit Shareomat überein. Der erste echte Monat (November 2026) ist
abgerechnet, und der QR-Zahlteil wurde mit einer Banking-App gelesen und bezahlt.

| Stand | Was |
|---|---|
| **Mit einer echten LEG im Einsatz** (Home-Assistant-Add-on) | Empfang und Auswertung der SDAT-Daten, Rohdatensicherung, LEG-Verwaltung und Vertrag, Monatsabrechnung, Rechnungen mit QR-Zahlteil, E-Mail-Versand |
| **Umgesetzt, mit automatischen Tests geprüft** | Zahlungseingänge und Auszahlung, Stornobelege und Mahnungen, mehrere LEG, Rollen, Datenexport, automatische Sicherung, Wiederherstellung |
| **In der Erprobung** | Automatik |
| **Umgesetzt, von mir noch nicht vollständig durchgespielt** | Eigenständiger Betrieb mit Docker, nativ mit Python oder als Linux-Dienst. Rückmeldungen sind willkommen |
| **Geplant** | ZEV und vZEV, Import von Bankdateien |

## Architektur

![Shareomat Systemlandkarte](docs/Architektur/Diagramm/01_Systemlandschaft.png)

Shareomat rechnet ausschliesslich mit den offiziellen Messdaten des
Netzbetreibers ab. Lokale Messungen und die Verbindung zu Emsomat liefern nur
Live-Werte und sind kein Abrechnungsnachweis.

Aufbau, Module, Seiten und bekannte Risiken: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).
Entscheidungen mit Begründung: [`docs/decisions/`](docs/decisions/README.md).

---

## Installation

### Als Home-Assistant-Add-on

1. In Home Assistant: **Einstellungen → Add-ons → Add-on-Store**
2. Dieses Repository als eigenes Repository hinzufügen:
   `https://github.com/bobis-code/shareomat`
3. **Shareomat** installieren, bei Bedarf MQTT und Swisseldex einstellen, starten.
4. [Login einrichten](#erstes-login).
5. Shareomat in der Seitenleiste öffnen und den Einrichtungsassistenten
   durchgehen (Gemeinschaft → Teilnehmer → Messpunkte → Vertrag).

Alle Optionen: [`ha_addon/README.md`](ha_addon/README.md).

### Eigenständig mit Docker

```bash
git clone https://github.com/bobis-code/shareomat.git
cd shareomat
cp config/leg_config.example.yaml config/leg_config.yaml

docker compose up --build
```

Weboberfläche öffnen: `http://localhost:8099`. Der Einmal-Code für das erste
Login steht im Protokoll (`docker compose logs shareomat | grep Einmal-Code`),
danach folgt derselbe Einrichtungsassistent.

Docker gibt den Port nur auf `127.0.0.1` frei. Für andere Geräte gehört ein
HTTPS-Proxy oder Tailscale davor, Shareomat nie direkt ins Internet stellen.

Ausführlich, auch nativ mit Python, als Linux-Dienst und mit Fehlersuche:
[`docs/local-setup.md`](docs/local-setup.md).

### Erstes Login

Shareomat ist mit einem Passwort geschützt, weil darin Rechnungen, Bankdaten
und Adressen stehen.

1. Shareomat starten und im Protokoll die Zeile suchen:

   ```text
   Shareomat Ersteinrichtung: Einmal-Code  ABCD-EFGH-JKLM  (gültig bis … UTC)
   ```

   Der Code gilt einmal und höchstens 24 Stunden. Nach einem Neustart steht
   ein neuer Code im Protokoll, solange noch kein Zugang eingerichtet ist.
2. Shareomat öffnen. Es erscheint **«Willkommen – Zugang einrichten»**.
3. Code eintragen, Benutzername wählen und ein Passwort mit **mindestens 12
   Zeichen** zweimal eingeben. Am einfachsten ist ein Satz, z. B. «Sonne
   scheint auf unser Dach 2026».
4. Auf dem eigenen Handy **«Auf diesem Gerät 30 Tage angemeldet bleiben»**
   ankreuzen. Ohne Häkchen endet die Anmeldung nach 30 Minuten ohne
   Benutzung oder spätestens nach 12 Stunden.
5. Weitere Personen erhalten unter **System → Benutzer** einen eigenen Zugang
   mit einer Rolle je LEG (LEG-Verwaltung, Abrechnung, Nur lesen).

| Problem | Lösung |
|---|---|
| Einmal-Code «ungültig oder abgelaufen» | Den neuesten Code aus dem Protokoll nehmen, bei Bedarf neu starten. |
| «Zu viele Fehlversuche von diesem Gerät» | 15 Minuten warten oder ein anderes Gerät nehmen. Das Konto selbst wird nie gesperrt. |
| Passwort vergessen | Option `reset_login` einschalten → neu starten → neuen Code aus dem Protokoll verwenden und neues Passwort festlegen → Option wieder ausschalten. |
| Handy verloren | Auf einem anderen Gerät **Mein Konto → «Alle anderen Geräte abmelden»**, danach Passwort ändern. |

Ausführlich: [`docs/Erstes_Login.md`](docs/Erstes_Login.md) und
[`docs/Anleitung_Zugang.md`](docs/Anleitung_Zugang.md).

---

## Wie abgerechnet wird

1. **Messdaten:** Der Netzbetreiber liefert die SDAT-Nachrichten über den
   Swisseldex Datahub (**System → Externe Daten → Swisseldex**).
2. **Aufteilung:** E66 enthält je Messpunkt und Viertelstunde die gesamte
   Energie, den LEG-Anteil und den Rest. Shareomat **übernimmt diese Aufteilung,
   wie sie ist**, und verteilt nie selbst. Die E31 mit den Monatssummen kommt in
   den ersten Arbeitstagen des Folgemonats. Sie bestätigt den Monat, und
   Shareomat vergleicht die Summen damit.
3. **Preise:** Es gelten nur die Preise der veröffentlichten Vertragsversion,
   mit den Ankündigungsfristen aus dem LEG-Mustervertrag.
4. **Freigabe:** Die Abrechnung zeigt offene Prüfpunkte, bevor sie von Hand
   freigegeben wird. Danach ist sie unveränderlich; korrigiert wird mit
   Stornieren und neu Berechnen.
5. **Belege:** Danach führt der **Monatsabschluss** durch die nächsten
   Schritte: Belege prüfen und freigeben → drucken oder per E-Mail senden →
   Zahlungseingänge erfassen → Produzenten auszahlen. Mahnungen werden ab
   5 Tagen nach Fälligkeit vorgeschlagen.

Details: [`docs/sdat_leg_import.md`](docs/sdat_leg_import.md) und
[ADR-0008](docs/decisions/ADR-0008-offizielle-sdat-zuteilung-als-zweiter-abrechnungsweg.md).

### Wie der Netzbetreiber aufteilt

Zum Nachvollziehen einer Lieferung: Die lokale Energie wird je Viertelstunde
**im gleichen Verhältnis auf alle** verteilt (Art. 19g StromVV, beschrieben in
VSE BD LEG-CH 2025). Das rechnet der Netzbetreiber, nicht Shareomat.

```text
P = Summe aller Einspeisungen       C = Summe aller Bezüge
L = min(P, C)                       (in der LEG geteilte Energie)

LEG-Bezug j       = Bezug_j       × L / C     Netzbezug j       = Bezug_j       − LEG-Bezug j
LEG-Einspeisung i = Einspeisung_i × L / P     Netzeinspeisung i = Einspeisung_i − LEG-Einspeisung i
```

Beispiel mit P = 8 kWh, C = 26 kWh, also L = 8 kWh:

| Messpunkt | Einspeisung | Bezug | LEG-Einspeisung | LEG-Bezug | Netzbezug |
|---|---|---|---|---|---|
| 1 | 5 | 5 | 5 | 5 × 8/26 = 1.538 | 3.462 |
| 2 | 3 | 1 | 3 | 1 × 8/26 = 0.308 | 0.692 |
| 3 | 0 | 20 | 0 | 20 × 8/26 = 6.154 | 13.846 |

Bezug und Einspeisung desselben Messpunkts werden innerhalb der Viertelstunde
nicht miteinander verrechnet (VSE BD LEG-CH 2025, Kap. 5 (1)).

## Externe Daten

Die Seite **Externe Daten** holt auf Wunsch offizielle Schweizer Referenzdaten.
**Keine davon fliesst in eine Abrechnung.** Ein API-Schlüssel ist nur für
ENTSO-E nötig.

| Quelle | Inhalt | Wofür |
|---|---|---|
| **ElCom** | Netzbetreiber und amtliche Tarife je Gemeinde | Vergleich |
| **BFE** | PV-Referenzmarktpreis nach Art. 15 EnFV | Nur zur Information |
| **SNB** | Wechselkurs EUR/CHF | Umrechnung der ENTSO-E-Preise |
| **ENTSO-E** | Day-Ahead-Preise der Schweiz (kostenloser persönlicher Token) | Übersicht und Emsomat |

## Einstellungen und Zugangsdaten

| Ort | Inhalt |
|---|---|
| **Weboberfläche** (Datenbank) | Alles, was sich mit der LEG ändert: Gemeinschaft, Teilnehmer, Messpunkte, Vertrag, Belege, Einstellungen |
| **Add-on-Optionen** bzw. `config/leg_config.yaml` | Technik: Pfade, Web, MQTT, Swisseldex, Sparkplug, E-Mail-Versand |
| **Zugangsdaten** | Nie in der Datenbank und nie in einer Sicherung (ADR-0012). Im Add-on über die Optionen; eigenständig in `config/secrets.yaml` (Vorlage `config/secrets.example.yaml`, unter Linux `chmod 600`) oder als Umgebungsvariable `SHAREOMAT_…` |

`config/leg_config.yaml`, `secrets.yaml` und `secrets.json` sind von Git
ausgeschlossen. Echte Passwörter gehören nie ins Repository.

MQTT ist freiwillig; eigenständig ist es ausgeschaltet, bis es eingestellt wird.

## Emsomat (optional)

Shareomat kann mit [Emsomat](https://github.com/bobis-code/Emsomat) Daten
austauschen, einer eigenen Home-Assistant-Integration zur Optimierung von
Batterie, Wärmepumpe und Elektroauto (lokal über MQTT mit **Sparkplug B**,
ADR-0004 und ADR-0006). Shareomat sendet LEG-Preise und eine
Verbrauchsprognose, Emsomat bestätigt die Übernahme. Das sind Live-Werte, die
Abrechnung verwendet sie nie. Keines der beiden Projekte braucht das andere.

Schnittstelle: [`docs/Architektur/Emsomat_Shareomat_MQTT_Vertrag.md`](docs/Architektur/Emsomat_Shareomat_MQTT_Vertrag.md).

## Für Entwickler

```bash
pip install -r requirements-dev.txt
pytest tests/
```

Der Quellcode liegt in `shareomat/` und `main.py`. `ha_addon/` enthält eine
abgeglichene Kopie, weil Home Assistant das Add-on aus diesem Ordner baut. Nach
einer Änderung am Code vor dem Commit abgleichen bzw. prüfen:

```bash
python tools/prepare_addon.py
python tools/prepare_addon.py --check
```

Regeln für Beiträge (auch für KI-Assistenten): [`AGENTS.md`](AGENTS.md).
Projektstruktur: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), Abschnitt 5.

## Haftungsausschluss

Shareomat ist ein Hilfsmittel für die Abrechnung, **kein zertifiziertes
Mess-, Abrechnungs- oder Buchhaltungssystem**.

- **Jede Rechnung und Gutschrift ist vor dem Versand vom Benutzer zu prüfen:**
  Mengen, Preise, Empfänger, Beträge, Bankverbindung und QR-Zahlteil.
- **Jede Zahlung und Auszahlung ist mit dem Bankkonto abzugleichen.** Shareomat
  führt keine Zahlungen aus; erfasste Zahlungen und Auszahlungen sind nur
  Nachweise.
- Massgebend sind die offiziellen Messdaten des Netzbetreibers und der
  unterschriebene LEG-Vertrag, nicht die Berechnung von Shareomat.
- Für die Einhaltung der LEG/ZEV-, Energie-, Steuer- und
  Buchhaltungsvorschriften ist die Gemeinschaft bzw. ihre Verwaltung selbst
  verantwortlich.
- Shareomat wird ohne jede Gewähr bereitgestellt. Soweit gesetzlich zulässig,
  wird **keine Haftung** übernommen, insbesondere nicht für falsche oder
  fehlende Rechnungen, falsche Beträge, Zahlungsfehler, Datenverlust oder
  daraus entstehende Folgeschäden.

Verbindlich ist der Wortlaut in [`LICENSE`](LICENSE) (Punkte 4 und 5).

## Lizenz

Shareomat steht derzeit unter einer **Closed-Beta-Lizenz**: Nutzung für eine
eigene Installation zu Test- und Evaluationszwecken, keine Weitergabe und
keine kommerzielle Nutzung ohne schriftliche Erlaubnis. Details:
[`LICENSE`](LICENSE). Versionen bis einschliesslich Commit `8fe12cb`
(06.09.2026) bleiben unter der MIT-Lizenz, siehe
[`LICENSE-MIT-HISTORICAL.md`](LICENSE-MIT-HISTORICAL.md).
