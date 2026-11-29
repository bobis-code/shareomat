# Lokales Setup

Anleitung, um Shareomat lokal auf dem eigenen Rechner zu starten — unabhängig
von Home Assistant. Zwei Wege stehen zur Wahl: Docker Compose (empfohlen,
kein lokales Python nötig) oder ein natives Python-Setup (für Entwicklung
oder falls kein Docker verfügbar ist). Beide starten dieselbe Anwendung mit
derselben Weboberfläche.

## Voraussetzungen

| Weg | Benötigt |
|---|---|
| Docker Compose | [Docker](https://docs.docker.com/get-docker/) mit Compose-Plugin |
| Native (Python) | Python 3.12 oder neuer, `pip` |

Beide Wege brauchen ausserdem `git`, um das Repository zu klonen.

---

## Weg 1: Docker Compose (empfohlen)

```bash
git clone https://github.com/bobis-code/shareomat.git
cd shareomat

# Technische Konfiguration einmalig anlegen:
cp config/leg_config.example.yaml config/leg_config.yaml

docker compose up --build
```

Beim ersten Start baut Docker das Image (`python:3.12-slim` als Basis,
Abhängigkeiten aus `requirements.txt`), danach startet der Container direkt.
`docker-compose.yml` bindet Port `8099` an den Host und mountet `./data` und
`./config` in den Container — Datenbank, Datenordner und Konfiguration liegen also
weiterhin im Projektordner, nicht nur im Container.

Weboberfläche öffnen: **http://localhost:8099**

Zum Stoppen: `Ctrl+C`, oder in einem zweiten Terminal `docker compose down`.
Für einen Neustart im Hintergrund: `docker compose up -d`.
Mit `restart: unless-stopped` startet Docker Shareomat nach einem Absturz und nach dem Hochfahren
des Rechners neu. Nach `docker compose stop` bleibt er gestoppt.

---

## Weg 2: Nativ mit Python

```bash
git clone https://github.com/bobis-code/shareomat.git
cd shareomat

# Virtuelle Umgebung (empfohlen, nicht zwingend):
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

pip install -r requirements.txt

cp config/leg_config.example.yaml config/leg_config.yaml

python main.py
```

Ohne Docker legt `main.py` den Ordner `data/state` beim ersten Start selbst
an. Die SQLite-Datenbank entsteht unter `data/shareomat.db`.

Weboberfläche öffnen: **http://localhost:8099**

Zum Stoppen: `Ctrl+C` im Terminal.

## Weg 3: Linux-Dienst (systemd)

Für einen Server oder eine VM ohne Docker (ADR-0027). Die Dateien liegen in `deploy/systemd/`.
Needs verification: Die Dienstdatei ist nur gegen den Code geprüft (Test), noch nicht auf einem
echten Linux-Rechner gestartet.

1. Systempakete für die PDF-Erzeugung (Debian/Ubuntu, wie im `Dockerfile`):

   ```bash
   sudo apt install python3 python3-venv libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-liberation
   ```

2. Eigener Benutzer ohne Anmeldung und der Programmcode:

   ```bash
   sudo useradd --system --home /var/lib/shareomat --shell /usr/sbin/nologin shareomat
   sudo git clone https://github.com/bobis-code/shareomat.git /opt/shareomat
   sudo python3 -m venv /opt/shareomat/.venv
   sudo /opt/shareomat/.venv/bin/pip install -r /opt/shareomat/requirements.txt
   ```

3. Konfiguration und Zugangsdaten. Die Zugangsdaten-Datei darf nur `shareomat` lesen; sonst
   verweigert Shareomat den Start:

   ```bash
   sudo install -d -m 0750 -o root -g shareomat /etc/shareomat
   sudo install -m 0640 -o root -g shareomat /opt/shareomat/deploy/systemd/leg_config.yaml /etc/shareomat/leg_config.yaml
   sudo install -m 0600 -o shareomat -g shareomat /dev/null /etc/shareomat/secrets.yaml
   ```

   Zugangsdaten (z. B. `swisseldex: {password: …}`) in `/etc/shareomat/secrets.yaml` eintragen.

4. Dienst einrichten und starten:

   ```bash
   sudo cp /opt/shareomat/deploy/systemd/shareomat.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now shareomat
   journalctl -u shareomat -f
   ```

Was der Dienst tut:

* Er läuft als Benutzer `shareomat`. Beschreibbar ist nur `/var/lib/shareomat` (Datenbank,
  Messdaten, Dokumente, Sicherungen). Der Ordner ist nur für `shareomat` lesbar.
* Nach einem Absturz startet systemd ihn nach 10 Sekunden neu. `systemctl stop` hält ihn an. Beim
  Stoppen beenden laufende Anfragen und Abrechnungen sauber.
* Der Webserver hört nur auf `127.0.0.1:8099`. Für andere Geräte siehe den nächsten Abschnitt.
* Liegen Sicherungen oder die Rohdatensicherung auf einem eingehängten Speicher, diesen Pfad in
  der Dienstdatei unter `ReadWritePaths` ergänzen.
* **Passwort vergessen:** In `/etc/shareomat/leg_config.yaml` `web.reset_login: true` setzen, den
  Dienst neu starten (`systemctl restart shareomat`). Der Einmal-Code steht dann im Protokoll
  (`journalctl -u shareomat`). Danach wieder auf `false` setzen.
* **Sicherung wiederherstellen** in der Oberfläche: Nach der Anforderung `systemctl restart
  shareomat`.

## Zugriff von anderen Geräten (HTTPS)

Shareomat ist ohne weitere Einstellung nur auf dem eigenen Rechner erreichbar (ADR-0024):

* Nativ hört der Webserver nur auf `127.0.0.1` (`web.bind`).
* Docker gibt den Port nur auf `127.0.0.1` des Rechners frei.

Unverschlüsseltes HTTP wird nur von diesem Rechner, über HA Ingress und von den Adressen in
`web.http_clients` angenommen. Von jedem anderen Gerät zeigt Shareomat die Seite «Nur über
HTTPS» mit der Adresse des Geräts.

Für den Zugriff von anderen Geräten:

1. Einen HTTPS-Proxy vor Shareomat stellen (z. B. Caddy, nginx, Traefik) oder Tailscale HTTPS
   verwenden.
2. Die Adresse, von der der Proxy Shareomat aufruft, unter `web.trusted_proxies` eintragen.
   Nur dann glaubt Shareomat dessen Angaben `X-Forwarded-Proto` und `X-Forwarded-For`.
   **Wichtig:** Läuft der Proxy auf demselben Rechner und fehlt der Eintrag, sieht jede Anfrage
   aus wie vom eigenen Rechner. Die HTTP-Regel greift dann nicht.
3. Nativ: `web.bind` nur ändern, wenn der Proxy auf einem anderen Rechner läuft.

Docker: Ein Browser auf demselben Rechner erscheint im Container mit dem Gateway des Netzes aus
`docker-compose.yml` (`172.29.99.1`, eingetragen in `SHAREOMAT_WEB_HTTP_CLIENTS`). Needs
verification: Zeigt die Seite «Nur über HTTPS» eine andere Adresse, diese Adresse dort eintragen.

---

## Erste Einrichtung

Unabhängig vom gewählten Weg ist die Datenbank beim allerersten Start leer.
Die Weboberfläche führt automatisch durch den Einrichtungsassistenten:

1. **Gemeinschaft** — Name und Adresse der LEG/ZEV
2. **Teilnehmer** — mindestens ein Produzent und ein Bezüger
3. **Messpunkte** — den Teilnehmern zugeordnete Zähler
4. **Vertrag** — Vertrags-Stammdaten, Preise, Veröffentlichung (erzeugt den
   ersten gültigen Tarif — siehe Haupt-README, Abschnitt "Quick start")

Alle vier Schritte lassen sich jederzeit über die Seitenleiste erneut öffnen
und anpassen; nichts davon steckt in `leg_config.yaml`, alles landet in
`data/shareomat.db`.

## Testdaten

Abgerechnet wird nur mit den offiziellen SDAT-Lieferungen des Netzbetreibers
(Swisseldex, siehe `docs/sdat_leg_import.md`). Das Einlesen von CSV-Dateien
aus `data/inbox/` wurde in 0.6.34 entfernt (ADR-0012).

Zum Ausprobieren ohne echte Daten gibt es eine synthetische Testinstallation:
`tests/fixtures/schema18_synthetic/` (eingefrorene Datenbank, entpacken und mit
`SHAREOMAT_DB_PATH` starten) oder für Lasttests `python -m tests.synthetic.load`.
Alle Werte darin sind erfunden.

## Daten- und Konfigurationsablage

| Pfad | Inhalt |
|---|---|
| `config/leg_config.yaml` | Technische Laufzeitkonfiguration (Pfade, MQTT, Swisseldex, Web-Port), ohne Zugangsdaten — von Git ignoriert |
| `config/secrets.yaml` | Zugangsdaten (Passwörter, ENTSO-E-Token), Vorlage `config/secrets.example.yaml`. Unter Linux `chmod 600`, sonst startet Shareomat nicht. Von Git ignoriert. Eine Umgebungsvariable `SHAREOMAT_…` hat Vorrang |
| `data/secrets.json` | Der unter «Externe Daten» eingegebene ENTSO-E-Token. Nie in der Datenbank und nie in der Sicherung |
| `data/shareomat.db` | Gemeinschaft, Teilnehmer, Messpunkte, Verträge, Abrechnungen, Belege — die eigentliche Anwendungsdatenbank |
| `data/metering.db` | Die offiziellen Messdaten (SDAT-Lieferungen des Netzbetreibers) wie geliefert, seit 0.6.37 (ADR-0015) |
| `data/state/` | Swisseldex-Empfangsarchiv und -Status, Sicherungen |

Sowohl im Docker- als auch im nativen Weg bleiben `data/` und `config/` im
Projektordner erhalten — ein Neustart (Container neu bauen, oder `python
main.py` erneut aufrufen) verliert keine Daten.

## Verbindungen und Zugangsdaten

Unter **System → Verbindungen** lassen sich E-Mail-Versand (SMTP), Swisseldex und MQTT in der
Weboberfläche einrichten (ADR-0016). Was in `config/leg_config.yaml` eingeschaltet ist oder einen
Benutzer nennt, hat Vorrang und wird dort nur angezeigt. Passwörter stehen im Geheimnisspeicher
`data/secrets.json`, nie in der Datenbank. SMTP gilt sofort, Swisseldex und MQTT nach einem
Neustart.

**Zugangsdaten sichern** legt die dort hinterlegten Passwörter als eine Datei, verschlüsselt mit
einer Passphrase, in den Sicherungsordner (`shareomat-zugangsdaten-<Zeit>.json`). Auf einem neuen
Rechner: Datei in den Sicherungsordner legen, auf derselben Seite auswählen und mit der Passphrase
übernehmen.

## SDAT-Dateien aus einem Ordner einlesen

Die Originale des Netzbetreibers lassen sich aus einem Ordner einlesen, zum Beispiel aus der
Rohdatenablage nach einer Wiederherstellung:

```bash
python -m shareomat.import_sdat pfad/zum/ordner --db data/shareomat.db
```

Es gelten dieselben Prüfungen wie beim Swisseldex-Empfang. Eine schon eingelesene Datei wird nicht
noch einmal eingelesen, und die Dateien werden nur gelesen. Bei mehreren LEGs wählt
`--leg leg-0002` die LEG. Ohne diese Angabe gehen die Dateien in die zuerst angelegte LEG.

## Mehrere LEGs

Unter **System → LEGs** lässt sich eine weitere LEG anlegen, archivieren oder zurückholen
(ADR-0017). Ab zwei LEGs:

* Oben erscheint eine Auswahl.
* Jede Seite einer LEG hat die Adresse `/leg/<kennung>/…`.

Jede LEG hat ein eigenes Swisseldex-Konto (ADR-0018):

* Eingerichtet wird es unter **System → Verbindungen**.
* Der Zeitplan steht unter **Externe Daten**.
* Die zuerst angelegte LEG behält die Werte aus der Konfigurationsdatei.

Unter **System → Verbindungen → Absender je LEG** versendet jede LEG über das Standardprofil (die
SMTP-Verbindung) oder über ein eigenes Absenderprofil (ADR-0019).

## Weitere Benutzer

Unter **System → Benutzer** lassen sich weitere Konten anlegen (ADR-0020):

* Jedes Konto bekommt ein Startpasswort. Beim ersten Anmelden setzt es ein eigenes.
* Jedes Konto bekommt pro LEG eine Rolle. Ohne Rolle hat es keinen Zugang zu der LEG.
* Gesperrt wird statt gelöscht.

## Automatische Sicherung

Unter **Einstellungen → Sicherung → Automatische Sicherung** (ADR-0026):

* Einschalten, Uhrzeit (Standard 02:00) und Anzahl (Standard 14) wählen. Gilt sofort.
* Täglich ab der Uhrzeit entsteht `shareomat-sicherung-auto-<Zeit>.zip`, geprüft wie jede Sicherung.
  Lief Shareomat zu der Zeit nicht, holt er sie am selben Tag nach.
* Sind mehr automatische Sicherungen da als eingestellt, löscht Shareomat die älteste, erst nach
  einer neuen, geprüften Sicherung. Von Hand erstellte Sicherungen löscht er nie.
* Die Messdaten sind davon nicht betroffen: Jede Sicherung enthält sie vollständig, und
  `metering.db` selbst wird nie gekürzt.

## Sicherung wiederherstellen

Eine Sicherung aus **Einstellungen → Sicherung** (`shareomat-sicherung-….zip`) lässt sich ohne
Home Assistant zurückspielen, auch auf einem neuen Rechner. Es gibt zwei Wege. Beide machen
dieselben Prüfungen.

**In der Oberfläche** (ADR-0025, nur Installations-Admin):

1. Eine Sicherung von einem anderen Rechner zuerst in den Sicherungsordner kopieren (angezeigt
   unter **Einstellungen → Sicherung**).
2. Unter «Sicherung wiederherstellen» die Sicherung wählen, das Passwort eingeben (immer nötig)
   und «Prüfen und beim nächsten Start wiederherstellen» wählen. Shareomat prüft die Sicherung
   sofort. Eine fehlerhafte Sicherung wird gar nicht erst angefordert.
3. Shareomat neu starten (Home Assistant: Add-on neu starten; Docker: `docker compose restart`).
   Der Start stellt die Sicherung wieder her, bevor irgendetwas die Datenbank öffnet.
   * Bis zum Neustart lässt sich die Anforderung zurücknehmen.
   * Wurde die Datei inzwischen verändert, lehnt der Start ab und ändert nichts.
   * Das Ergebnis steht danach unter **Einstellungen → Sicherung**. Eine Ablehnung erscheint
     zusätzlich als Warnung.

**Auf der Kommandozeile:**

1. **Shareomat beenden** (Docker: `docker compose stop`; nativ: Prozess beenden).
2. Wiederherstellen, im Projektordner:

   ```bash
   python -m shareomat.restore pfad/zur/shareomat-sicherung-20261128T090000Z.zip --db data/shareomat.db
   ```

   Ohne `--db` gilt `SHAREOMAT_DB_PATH` bzw. `data/shareomat.db`.
3. Shareomat wieder starten. Ist die Sicherung von einer älteren Version, migriert der Start
   die Datenbank wie bei jedem Update, mit eigener geprüfter Kopie.

Was dabei geschieht:

* Geprüft wird alles **vor** jeder Änderung, auf einer entpackten Kopie:
  * jeder Eintrag gegen das Inhaltsverzeichnis, mit Grösse und SHA-256;
  * keine fremden Pfade;
  * `integrity_check`;
  * Schema-Version: Eine Sicherung einer neueren Shareomat-Version wird abgelehnt.

  Schlägt etwas fehl, bricht die Wiederherstellung ab und **ändert nichts**. Das gilt auch, wenn
  der bisherige Stand nicht ganz zur Seite gelegt werden kann (z. B. weil Shareomat noch läuft):
  Was schon verschoben war, kommt zurück.
* Was bisher im Datenordner lag, wandert unverändert nach `vor-wiederherstellung-<Zeit>/`:
  die Datenbank, `metering.db`, die Dokumente, `live.db` und `coordinator.db`. Eine Sicherung ab
  0.6.37 enthält `metering.db` und wird ohne sie abgewiesen.
* Swisseldex-Originale ohne geprüfte Kopie in der Rohdatenablage (ab 0.6.38 in jeder Sicherung)
  landen in `originale-aus-sicherung-<Zeit>/` neben der Datenbank. Sie sind Beleg; die Werte stehen
  in `metering.db`. Bei Bedarf liest `python -m shareomat.import_sdat` sie ein. Es wird nichts gelöscht und
  nichts überschrieben. `live.db` und `coordinator.db` entstehen beim Start neu.
* Alle Login-Sitzungen der wiederhergestellten Datenbank sind beendet; man meldet sich neu an.
  Die Wiederherstellung steht im Audit-Protokoll.
* Zugangsdaten (MQTT, Swisseldex, SMTP, ENTSO-E-Token) sind nicht in der Sicherung. Sie gehören
  in `config/secrets.yaml` (oder in Umgebungsvariablen) und müssen auf einem neuen Rechner dort
  wieder eingetragen werden; einen unter «Externe Daten» eingegebenen Token dort neu eingeben.

Jede neue Sicherung besteht diese Prüfungen schon beim Erstellen (Wiederherstellungsprobe):
Eine Datei in der Sicherungsliste lässt sich also öffnen.

## Fehlersuche

Teilnehmer- und Messpunkt-IDs dürfen Umlaute, Leerzeichen und Sonderzeichen
enthalten. Die Bearbeitungslinks kodieren diese als URL-Pfadsegment. Nach einer
Änderung der ID muss der Bearbeitungslink über die jeweilige Teilnehmer- oder
Messpunktliste neu geöffnet werden.

- **`http://localhost:8099` antwortet nicht (Docker):** Prüfen, ob der
  Container läuft (`docker compose ps`) und ob Port 8099 bereits von einem
  anderen Prozess belegt ist. Bei Bedarf in `docker-compose.yml` und
  `config/leg_config.yaml` einen anderen Host-Port eintragen (beide Werte
  müssen zusammenpassen).
- **Seite zeigt eine Fehlermeldung statt der Einrichtung:** Meist eine
  fehlerhafte oder fehlende `config/leg_config.yaml` — Shareomat startet die
  Weboberfläche trotzdem (kein Absturz), zeigt den Grund aber als
  Warnbanner an. `config/leg_config.example.yaml` erneut als Vorlage
  kopieren und die YAML-Syntax prüfen.
- **`ModuleNotFoundError` beim nativen Start:** `pip install -r
  requirements.txt` erneut ausführen, ggf. in der aktivierten virtuellen
  Umgebung.
- **MQTT-Warnung im Dashboard:** Nur relevant, falls `mqtt.enabled: true`
  gesetzt wurde — für den reinen Weboberflächen-Betrieb kann dieser
  Abschnitt in `leg_config.yaml` unverändert (`enabled: false`) bleiben.

## Nächste Schritte

- Tests laufen lassen: `pip install -r requirements-dev.txt && pytest tests/`
  (siehe Haupt-README, Abschnitt "Running tests").
- Für den Betrieb als Home-Assistant-Add-on statt eigenem Container: siehe
  Haupt-README, Abschnitt "Optional: run as a Home Assistant add-on".
