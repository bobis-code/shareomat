# Shareomat — Home Assistant Add-on

Swiss LEG settlement engine running as a standalone Home Assistant Add-on
(ZEV/vZEV planned, not yet supported).

Imports the grid operator's official SDAT data from the Swisseldex Datahub,
takes over its split between LEG and grid energy, and turns it into checked
monthly billing runs, invoices and credit notes with a Swiss QR payment part.
Optional MQTT Discovery sensors — no HA Python dependency, no custom component.

---

## Architecture

```
Shareomat Add-on Container
        ↓ MQTT Discovery
Home Assistant (Mosquitto broker)
```

Shareomat remains fully independent. HA only sees MQTT sensors.

---

## Installation

1. In Home Assistant: **Settings → Add-ons → Add-on Store**
2. Click the three-dot menu → **Repositories**
3. Add: `https://github.com/bobis-code/shareomat`
4. Find **Shareomat** and click **Install**

---

## Configuration

The add-on options below cover technical infrastructure only. **Gemeinschaft,
Teilnehmer, Messpunkte, Vertrag, and automation settings are configured in the
Shareomat web interface itself** (open the add-on's Web UI / Ingress panel),
not here — see "Ersteinrichtung" below.

| Option | Description | Default |
|--------|-------------|---------|
| `mqtt_host` | MQTT broker hostname or IP | `core-mosquitto` |
| `mqtt_port` | MQTT broker port | `1883` |
| `mqtt_username` | MQTT username (optional) | |
| `mqtt_password` | MQTT password (optional) | |
| `base_topic` | Root MQTT topic prefix | `shareomat` |
| `discovery_prefix` | HA MQTT Discovery prefix | `homeassistant` |
| `command_topic_enabled` | Not used since 0.6.34 (the `run_once` command went with the CSV run) | `true` |
| `sparkplug` → `mode` | Emsomat connection: `auto` finds the Emsomat on this Home Assistant, `manual` uses the two values below, `off` disables it | `auto` |
| `sparkplug` → `node_id` | Emsomat node ID, only used with `manual` | `emsomat-node` |
| `sparkplug` → `group_id` | Emsomat Sparkplug group, only used with `manual` | `emsomat` |
| `timezone` | Timezone for report timestamps | `Europe/Zurich` |
| `log_level` | Log verbosity (`debug/info/warning/error`) | `info` |
| `mqtt_tls` / `mqtt_ca_cert` | MQTT broker TLS | `false` / |
| `ingress_enabled` | Enable the Shareomat web interface | `true` |
| `entsoe_api_token` | ENTSO-E token for day-ahead prices to Emsomat (optional). Wins over the entry on *Externe Daten* | |
| `share_inbox`, `email_*` (IMAP import) | Not used since 0.6.34: meter data comes only from the grid operator via Swisseldex. The options stay so that an existing configuration keeps loading; they will be removed with the new configuration interface. | |

## Ersteinrichtung

**Erstes Login (ab 0.6.0):** Shareomat ist mit einem Passwort geschützt.
Nach dem Start steht im **Protokoll** des Add-ons eine Zeile
«Shareomat Ersteinrichtung: Einmal-Code XXXX-XXXX-XXXX». Shareomat öffnen,
den Code eintragen, Benutzername und ein Passwort mit mindestens 12 Zeichen
festlegen. Auf dem eigenen Handy «30 Tage angemeldet bleiben» ankreuzen.
Passwort vergessen: Option `reset_login` einschalten, Add-on neu starten,
neuen Code aus dem Protokoll verwenden, Option wieder ausschalten.
Schritt für Schritt: `docs/Erstes_Login.md` im Repository.

Nach dem Login führt beim ersten Start (leere Datenbank) ein
Einrichtungsassistent durch: Gemeinschaft → Teilnehmer → Messpunkte →
Vertrag. Danach lassen sich Teilnehmer, Messpunkte und Vertrag
jederzeit über die Weboberfläche verwalten — Änderungen gelten sofort, ohne
Add-on-Neustart.

Preise stehen nur im Vertrag: Abgerechnet wird jeder Tag mit den Preisen der
Vertragsversion, die an diesem Tag gilt, unter Einhaltung der im
LEG-Mustervertrag vorgesehenen Ankündigungsfristen. Die Tarife-Seite enthält
nur Vergleichsprodukte der Netzbetreiber und bestimmt keinen LEG-Preis.

### Meter data

Meter data comes only from the grid operator: the official SDAT deliveries
(E66, E31) arrive through the Swisseldex Datahub and are imported
automatically (see *Automatic Swisseldex sync* below). Billing uses the grid
operator's split as it is. The former CSV path (inbox, upload, IMAP and share
import, automatic run, reports) was removed in 0.6.34; files left in
`/config/shareomat/inbox/`, `archive/` and `reports/` are not touched and can
be deleted by hand.

Roles: `producer` · `consumer` · `producer_consumer` · `grid`

`role` is used as a plausibility check (at least one producer and one consumer must exist) and for the completeness check of the official data per channel.

---

## Data Storage

Runtime data is persisted in the HA config area, and admin data in the
add-on's own persistent `/data` (both survive add-on updates):

```
/config/shareomat/
├── leg_config.yaml   ← auto-generated technical config from add-on options
└── state/            ← Swisseldex archive and receiver state

/data/
├── shareomat.db       ← Gemeinschaft/Teilnehmer/Messpunkte/Vertrag/Abrechnung/Belege/Einstellungen
├── metering.db        ← the grid operator's SDAT deliveries as received (since 0.6.37)
├── coordinator.db     ← forecasts and day-ahead prices for Emsomat (recomputable; the demand
│                         forecast is computed from the SDAT values in metering.db since 0.6.43)
├── migration/<time>/  ← check report of the schema-19 migration (no personal data)
└── documents/beitritte/ ← uploaded signed join declarations

/share/shareomat/backups/  ← backups from Einstellungen → Sicherung (visible over Samba)
```

### Backups (Einstellungen → Sicherung)

`/data` is private to the add-on and not reachable over Samba. The button
**Sicherung erstellen** writes one ZIP to `/share/shareomat/backups/`:

* `shareomat.db`: a consistent copy made with SQLite's online backup API,
  checked with `PRAGMA integrity_check` before it is kept,
* `metering.db` (since 0.6.37): the SDAT deliveries, copied right after `shareomat.db`; every
  source file of a released billing must be in it, otherwise no backup is written,
* `originals/` (since 0.6.38): the received Swisseldex originals that have **no verified copy**
  on the network storage (raw backup off, or not yet copied). The only copy of original data is
  never left out. A restore puts them into `originale-aus-sicherung-<time>/` next to the
  database (evidence only; the values are in `metering.db`),
* `documents/beitritte/`: the uploaded signed declarations,
* `manifest.json`: schema version and SHA-256 of every file (re-checked
  after writing).

Credentials (MQTT, Swisseldex, SMTP passwords, the ENTSO-E token) are **not** included. Since
0.6.35 the add-on writes them to `/data/secrets.yaml` (readable by the add-on only) instead of
`/config/shareomat/leg_config.yaml`, and the ENTSO-E token is no longer in the database: on the
first start it moves from there into `/data/secrets.json`, and the database is rebuilt so no copy
of it stays in the file. Backups made before 0.6.35 still contain the token. The backup file
contains all personal data of the community, so store it safely.
Downloading needs the password again if it was last entered more than
10 minutes ago, and every creation and download is in the audit log.
Shareomat never deletes old backups.

Since 0.6.32 every backup passes a **restore probe** before it is kept: the ZIP is checked entry
by entry and the database is extracted and opened as a restore would do it.

**Restoring** works on the command line, for a standalone installation (Docker, Linux, a new
computer): `python -m shareomat.restore <backup.zip> --db <path/to/shareomat.db>` with
Shareomat stopped. Existing data is moved to `vor-wiederherstellung-<time>/`, never deleted;
see `docs/local-setup.md` (German). Inside the add-on there is no command line yet: to restore
the add-on itself, use a Home Assistant backup (it contains `/data`). Restoring from the web
interface follows with the rebuild.

### Update to schema 19 (0.6.36)

The first start of 0.6.36 rebuilds the database (ADR-0012, ADR-0014). It checks itself:

1. A verified copy of the current database is made next to it
   (`shareomat.before-schema-19-from-18-<time>.db`).
2. The old data is checked first. Prices are checked per day: a tariff whose price differs
   from its contract version stops the migration.
3. The new database is built from the copy in `migration/<time>/`, and every value is compared
   with the old one by a second, independent derivation.
4. A report (`report.json`, `report.html`) without personal data is written to the same folder.
5. **Everything matches:** the new database replaces the old one, the copy from step 1 stays.
   **Anything does not match:** nothing is switched, the data stays exactly as it was, the
   copies are removed again, and Shareomat starts in **maintenance mode**. Every page then shows
   the report, nothing else runs (no Swisseldex import, no Emsomat data, no billing). The way
   back is to install 0.6.35 again or restore a backup.

What changes for you:

* The LEG price comes only from the published contract. There is no tariff form any more.
  A tariff without contract is listed in the report and not taken over.
* A metering point belongs to a participant **from a date** (Messpunkt → «Zuordnung zum
  Teilnehmer»). A tenant or owner change is entered from a day on. Days in a released billing
  can't be changed any more.
* «Deaktivieren» is now «Archivieren». An archived participant or metering point is hidden.
  Archiving needs the assignment ended first.
* Every new billing run keeps its price sections, and its values per metering point and per day.

Only schema 18 (0.6.13 to 0.6.35) is migrated. An older database is refused with a message:
install 0.6.35 first and start it once.

### Update to schema 20 (0.6.37)

The first start of 0.6.37 moves the SDAT deliveries from `shareomat.db` into `metering.db`
(ADR-0015), checked the same way: verified copy, every row compared, report in
`migration/<time>-schema20/`, maintenance mode on any deviation. Updating from 0.6.35 runs both
steps (18 → 19 → 20) in one start.

A billing release is no longer aborted by a login or a change in another part of Shareomat; only a
change of data the billing depends on (or a new delivery) still stops it.

SDAT files from a folder (for example the raw backup) can be read with
`python -m shareomat.import_sdat <folder>` (standalone installation; the files are only read).

### Connections in the web interface and «Zugangsdaten sichern» (0.6.38)

**System → Verbindungen** sets up the outgoing mailbox (SMTP), the Swisseldex mailbox and the
MQTT broker (ADR-0016). A connection that is switched on (or names a user) in the add-on options
keeps coming from there and is only shown on the page; switch it off in the options to manage it in
the web interface. SMTP applies at once, Swisseldex and MQTT after a restart. Passwords are only
shown as «hinterlegt», changing one needs your password again, and they never go into the database
or a backup.

**Zugangsdaten sichern** writes the passwords entered there as one file encrypted with a passphrase
(AES-256-GCM, key from the passphrase with scrypt) into `/share/shareomat/backups/`. On a new
computer put the file into the backup folder and take it over on the same page with the passphrase.

### Several LEGs (0.6.39, 0.6.40)

**System → LEGs** creates, archives and restores a LEG (ADR-0017). Shareomat gives each LEG a key
(`leg-0001`, `leg-0002`, …) that is never reused. With more than one LEG, a selector at the top
switches between them, and every page of a LEG has its address `/leg/<key>/…`; with one LEG
nothing changes. Participants, contracts, meter data, billing and documents of one LEG are never
shown in another. Rights are checked per LEG on every request; only the installation admin
reaches the System pages. **System → Benutzer** (0.6.42, ADR-0020) creates further accounts with a
start password (the account sets its own at the first login), gives a role per LEG («LEG-Verwaltung»,
«Abrechnung», «Nur lesen»), locks and unlocks accounts and sets a new start password. Accounts are
locked, never deleted. You can't lock yourself out: your own account and the last installation admin
are protected.

«Auf diesem Gerät angemeldet bleiben» lasts at most 30 days and ends after 7 days without use
(0.6.45, ADR-0023). On the page Benutzer you can switch it off, e.g. for a server reachable from the
internet; switching off logs those devices out. Old sessions (30 days after they ended) and login
attempts (after 90 days) are deleted daily; the audit log is never deleted.

Shareomat accepts a login or a session over plain HTTP only from the computer itself, via HA Ingress
or from listed addresses (0.6.46, ADR-0024). In the add-on nothing changes: it is reached through
Ingress, and HTTPS towards the browser is the job of Home Assistant. HTML pages now carry a strict
Content-Security-Policy.

The installed version is shown at the bottom left of the menu, below the LEG name (0.6.47).

A backup can be restored from **Einstellungen → Sicherung** (0.6.48, ADR-0025): choose it, enter your
password, and restart the add-on. The backup is checked at once; the restart restores it before
anything else runs. The current state is moved to `vor-wiederherstellung-<time>/`, never deleted. A
backup from another computer must first be copied to `share/shareomat/backups` (e.g. via Samba).

Opening **Einstellungen** (the first page of «System») no longer wakes up the network storage of the
raw backup (0.6.49): it only reads which storages are mounted. A sleeping NAS made the page wait.
Whether the storage is reachable shows «Speicher testen»; every raw backup checks it anyway.

**Automatic backup** (0.6.50, ADR-0026): off after the update; switch it on under **Einstellungen →
Sicherung**. Daily from 02:00 (made up the same day if Shareomat was not running), into
`/share/shareomat/backups`. The last 14 automatic backups are kept; only automatic ones
(`shareomat-sicherung-auto-…`) are deleted, oldest first and only after a new one is written and
checked. Backups made by hand are never deleted, and no measured value is ever deleted with a backup.

**Day-ahead prices** (0.6.51): **System → Externe Daten** lists today's and tomorrow's ENTSO-E day-ahead
prices per hour in CHF/kWh, with low, mean and high per day. «Jetzt abrufen» fetches them also without
Emsomat (needs the ENTSO-E token). If the SNB rate is not available the page says that the CHF values
used the neutral 1.0 and are only approximate. Not used for billing: Shareomat bills with the contract
prices only. The BFE reference price is also shown for information only.

The monthly billing preview and the release are faster for larger LEGs (0.6.52, ADR-0028): for 1000
synthetic participants 224 to 351 s instead of 838 s on the development computer. The result is the same.

**Data export** (0.6.53, ADR-0029): **Abrechnung → Datenexport** writes results per participant and
metering point, daily values and quarter hours of one LEG as Excel or technical CSV, in a ZIP with a
manifest. A released billing gives its frozen values; its quarter hours come only from the files of
that run and must add up to them exactly, otherwise there is no export. A free period is marked as not
released. Installation admin and LEG-Verwaltung only, with the password again and an audit entry. The
file lies in `/data/exports` and is deleted after an hour and at every start.

**A day is billed once** (0.6.54, ADR-0030): days that are already in a released billing of the LEG can't
be released again, and runs released twice before get no documents until one is cancelled. Cancelling
the documents and the billing and computing again stays possible.

The history of a participant shows only events of its own LEG (0.6.54). Before, two LEGs with the same
participant code saw each other's entries.

**Automation per LEG** (0.6.55, ADR-0031): **Abrechnung → Automatik** has one independent switch per step,
all off after the update: create the billing draft, create the documents after you released, send them by
e-mail (off / test / real). Test sends everything to one address, marked [TEST], and nothing counts as
delivered; real needs the password. Each step has a dry run and «Jetzt einmal ausführen». The release
always stays by hand. It stops itself after a failed or unclear e-mail, an unexpected error, a restore or
in a copied database, and goes on only with your password. No bank orders, no automatic reminders. The page
is a control page in the order of a month, with the switches for fetching the metering data, for an e-mail
to you when the automation stopped itself, and for the automatic backup.

Each LEG has its own Swisseldex account (ADR-0018). The first LEG keeps the add-on options, its
receive folder and its raw backup folder. A further LEG is set up under **System → Verbindungen**
only, receives into `state/swisseldex-<key>`, backs up into `<subfolder>/<key>` on the same
network storage and imports into its own LEG; its schedule is set under **Externe Daten**
(choose the LEG above the Swisseldex block). Each LEG finds its CommunityID through its own
metering points, and a new delivery for one LEG no longer stops a billing release in another.
`python -m shareomat.import_sdat <folder> --leg <key>` reads a folder into a chosen LEG.

Each LEG sends its e-mails from its own sender (0.6.41, ADR-0019). The SMTP connection is the
standard profile of the installation; **System → Verbindungen → Absender je LEG** adds further
sender profiles (own mailbox and password) and chooses the profile of each LEG. Several LEGs may
share one. Every preview shows «Von» before sending, and «Test senden» under E-Mail-Vorlagen of a
LEG goes through its profile.

MQTT, Sparkplug (Emsomat), the relay and WAN belong to the first LEG (0.6.44, ADR-0022): forecast,
prices for Emsomat, Live-Energie and the HA sensors always work with it, nothing of another LEG
reaches your Emsomat. Live-Energie pages of another LEG say that it exists only for the first LEG
for now. Own connections for further LEGs are not built yet.

### Automatic Swisseldex sync

Externe Daten → Swisseldex: tick **Automatisch abholen**, choose the interval (1, 3, 6, 12 or
24 hours) and save. It applies at once, without restarting the add-on, and is stored in
Shareomat. Until it is saved there, the add-on options `swisseldex.auto_sync` and
`sync_interval_hours` apply as the initial value. Each sync fetches new files, backs them up
(see below) and imports them. Billing and sending are never automatic. Swisseldex keeps
messages for at most 30 days, so leave it on.

### Raw backup of the Swisseldex originals (network storage)

Settings → **Rohdatensicherung**. Shareomat copies every file fetched from the Swisseldex
Datahub, unchanged and write-once, to a network storage, before it archives or imports it. It
then reads the copy back and checks its SHA-256 (ADR-0010). Add the storage in Home Assistant
(Settings → System → Storage) with usage **Share**: it appears as `/share/<name>`, and the
add-on already maps `share:rw`. Next to each file there is a `<name>.sha256` proof file.
Shareomat never overwrites, renames or deletes anything there. With the mode "Pflicht"
(required), a file without a verified backup is neither archived nor imported. An interrupted
copy is completed automatically on the next sync. **Speicher testen** writes one small test
file to `verbindungstest/`, reads it back and proves that the storage refuses overwriting.
Switching to "Pflicht" runs the test first.

### Sending documents by e-mail

Shareomat can send invoices, credit notes, cancellation notices, reminders and the welcome
e-mail (with the contract package) itself, each with the document as a PDF (ADR-0011). It only
sends when you press the button, after a preview of recipient, text and PDF.

1. Configuration → section **smtp**: `enabled`, `host` (Gmail: `smtp.gmail.com`), `port`
   465 with `security: ssl` or 587 with `starttls`, `username`, `password`, `from_address`,
   optionally `from_name`. Gmail and other providers with 2-Step Verification need an
   **App Password**. There is no unencrypted mode.
2. Restart the add-on.
3. **E-Mail-Vorlagen** → **Test senden**: enter any test address and choose a sample invoice,
   a sample credit note or the plain connection test. The sample runs exactly like a real
   document: your template, letterhead, bank account and QR payment part, PDF attached. It is
   made for the fictitious person Max Muster, never stored, and marked: the subject starts with
   `[TEST]`, the PDF says "MUSTER – nicht bezahlen", and so does the QR message. At most 20 test
   e-mails per hour, each one in the audit log. Open the PDF and scan the QR payment part once
   with a banking app.

**Contract notice** (Checkliste → *Mitteilungen senden*): choose the participants, the way
(e-mail, letter, handed over) and the date, then **Vorschau** (each e-mail with the contract as
PDF attachment, plus *Test an mich senden*) or **Senden**. A notice counts as given only once the
e-mail was sent or the letter was created; both are filed under Dokumente → *Meldungen &
Mitteilungen*. The text is the e-mail template *Vertragsmitteilung*. The same form, for one
participant, is in that participant's section *Mitteilung / Zustimmung*; there *Mitteilung
zurücknehmen* removes a wrongly recorded notice so it can be sent again (the sent e-mail stays
under Dokumente).

The PDF is made from the frozen document, exactly as it prints. Nothing is fetched while it is
made. The only font in the image is Liberation Sans, which the QR-bill rules permit. Every
attempt is logged. If the connection breaks after the hand-over, the document shows
"Ergebnis unklar": check the mailbox's "Gesendet" folder before sending again.

### Home Assistant backups

The add-on is backed up **cold** (`backup: cold` in `config.yaml`): Home
Assistant stops Shareomat for the duration of its backup, so
`/data/shareomat.db` is never copied in the middle of a write. For
Shareomat this is the same as a normal add-on stop.

For daily backups set up Home Assistant's automatic backup (Settings →
System → Backups) with Shareomat among the apps and a location outside the
machine (external disk or network storage with usage "Backup"). Home
Assistant backups are encrypted by default: keep the emergency kit (encryption key)
and the login outside the Home Assistant machine, otherwise a backup can't
be restored on new hardware. `/share/shareomat/backups/` is only in a Home
Assistant backup if the share folder is selected.

---

## MQTT Topics

| Topic | Retained | Description |
|-------|----------|-------------|
| `shareomat/status` | yes | `starting` · `ok` · `error` · `offline` (LWT). Since 0.6.33 `ok` as soon as Shareomat runs, and the last status is sent again after a reconnect |
| `shareomat/live/*` | yes | Live values (Live-Energie) |

Since 0.6.34 the engine device in Home Assistant has only the sensor
*Shareomat Engine Status*, published at every start. The entities of the
former CSV run (*Last Run*, *Inbox Files*, *Report Count*, *Last Error*, the
button *Run Now*, the switch *Auto Scan* and the six billing sensors per
participant) are removed from Home Assistant at startup, and their retained
values on the broker are cleared.

---

## Building

The add-on build context contains a generated copy of the canonical Python
source from the project root. Refresh it before building or publishing:

```bash
./prepare_addon.sh
```

### Local Docker build (from project root)

```bash
docker build -f ha_addon/Dockerfile ha_addon
```

### Sync check

```bash
python tools/prepare_addon.py --check
```
