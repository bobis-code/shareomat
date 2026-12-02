# ADR-0027: Linux-Dienst (systemd) und Neustartregel für Docker

## Status

Angenommen (29.11.2026). Umsetzung von Konzept 14.1 (Schritt P11, letzter Teil). Kein neues
Add-on: betrifft nur den Betrieb mit Linux und Docker.

Verhältnis zu anderen ADRs:

* **ADR-0024:** Der Dienst hört wie jede eigenständige Installation nur auf `127.0.0.1`.
* **ADR-0012 Punkt 10:** Zugangsdaten stehen in einer eigenen Datei, die nur Shareomat lesen darf.

## Kontext

* Konzept 14.1 nennt drei Umgebungen: HA-Add-on, Docker und Linux/VM. Für Linux gab es keine
  Dienstdatei, nur den Start mit `python main.py`.
* `docker-compose.yml` hatte `restart: "no"`. Nach einem Absturz oder Neustart des Rechners blieb
  Shareomat aus.

## Entscheidung

1. **systemd-Dienst** `deploy/systemd/shareomat.service`, mit einer passenden Konfiguration
   `deploy/systemd/leg_config.yaml`:
   * eigener Benutzer `shareomat` ohne Anmeldung;
   * Programm in `/opt/shareomat` mit eigener Python-Umgebung (`.venv`);
   * Konfiguration und Zugangsdaten unter `/etc/shareomat/`;
   * Daten unter `/var/lib/shareomat` (von systemd angelegt, Rechte 0700, `UMask=0077`).
2. **Härtung:** Nur der Datenordner ist beschreibbar (`ProtectSystem=strict`, `ReadWritePaths`).
   Dazu `NoNewPrivileges`, `PrivateTmp`, `ProtectHome` und weitere Schutzschalter von systemd.
3. **Neustart nach einem Absturz** (`Restart=on-failure`, nach 10 s). Ein geordneter Stopp bleibt
   gestoppt. `TimeoutStopSec=30` lässt den 15 Sekunden dauernden geordneten Stopp von `main.py`
   zu Ende laufen.
4. **Docker:** `restart: unless-stopped`. Nach einem Absturz und nach dem Hochfahren startet Docker
   Shareomat neu; `docker compose stop` bleibt gestoppt.
5. **Prüfung:** Ein Test gleicht beide Dateien mit dem Code ab:
   * die Umgebungsvariablen;
   * die Pfade;
   * die Stoppzeit gegen die Dauer des geordneten Stopps;
   * die Neustartregel.

   Needs verification: Die Dienstdatei ist noch nicht auf einem echten Linux-Rechner gestartet
   worden.

## Nicht Teil dieser Entscheidung

* Pakete für Linux-Distributionen (deb, rpm).
* Einrichtung des HTTPS-Proxys. Dafür gibt es Hinweise in `docs/local-setup.md`, aber keine
  fertige Datei.

## Konsequenzen

* Eine Installation auf Linux braucht weder Docker noch Home Assistant und läuft nach einem
  Neustart des Rechners von selbst.
* Wer Sicherungen auf einem eingehängten Speicher ablegt, muss diesen Pfad in der Dienstdatei
  freigeben (`ReadWritePaths`).

## Betroffene Dateien

* `deploy/systemd/shareomat.service`, `deploy/systemd/leg_config.yaml`, `docker-compose.yml`
* `docs/local-setup.md`
* Tests: `tests/test_deployment_p11.py`
