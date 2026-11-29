# ADR-0024: Webzugriff ohne Ingress: Bind-Adresse, HTTP-Regel, Sicherheits-Kopfzeilen

## Status

Angenommen (30.11.2026). Umsetzung von E13 und Konzept 14.3 (Schritt P11, erster Teil).
Gebaut in 0.6.46.

Verhältnis zu anderen ADRs:

* **ADR-0023:** Die Anmelderegeln gelten unverändert. Diese Entscheidung regelt, über welche
  Verbindung man sich überhaupt anmelden kann.

## Kontext

* Der Webserver band fest an `0.0.0.0`, also an alle Netzwerkadressen. Auf einem Linux-Rechner
  ohne Docker war Shareomat damit ungefragt im ganzen Netz erreichbar.
* Über unverschlüsseltes HTTP von einem anderen Gerät zeigte die Anmeldeseite nur einen Hinweis.
  Passwort und Sitzungscookie gingen trotzdem unverschlüsselt durchs Netz.
* Die Sicherheits-Kopfzeilen waren für den Betrieb hinter Ingress gedacht. Für den direkten
  Zugriff waren sie nicht geprüft (Konzept 14.3: «Needs verification»).

## Entscheidung

1. **Bind-Adresse** einstellbar: `web.bind` in der Konfigurationsdatei oder die
   Umgebungsvariable `SHAREOMAT_WEB_BIND` (die Umgebung gewinnt).
   * Standard: `127.0.0.1`, nur dieser Rechner.
   * HA-Add-on: `0.0.0.0` im Add-on-Container, damit Ingress ihn erreicht. Das Add-on öffnet
     keinen eigenen Port.
   * Docker-Image: `0.0.0.0` im Container. `docker-compose.yml` gibt den Port nur auf
     `127.0.0.1` des Rechners frei, wie bisher.
   * Eine ungültige Adresse verhindert den Start sichtbar.
2. **Unverschlüsseltes HTTP** ist nur erlaubt von:
   * diesem Rechner (Loopback);
   * HA Ingress (der Supervisor);
   * Adressen oder Netzen in `web.http_clients` bzw. `SHAREOMAT_WEB_HTTP_CLIENTS`, z. B. der
     Docker-Brücke auf demselben Rechner.

   Von überall sonst braucht es HTTPS über einen eingetragenen Proxy (`trusted_proxies`). Sonst
   zeigt Shareomat die Seite «Nur über HTTPS» (Status 403) mit der Adresse des Geräts. Das gilt
   für die Anmeldeseiten und für jede Seite mit Sitzung: Ein Sitzungscookie wird über so eine
   Verbindung nicht verwendet.
3. **Es zählt das echte Gerät.** Hinter einem eingetragenen Proxy ist das die weitergeleitete
   Adresse. Ein eingetragener Proxy, der unverschlüsselt ins Netz ausliefert, fällt damit auf.
   Ein lokaler Proxy, der **nicht** eingetragen ist, sieht aus wie dieser Rechner. Die Anleitung
   warnt davor.
4. **HA-Add-on:** `web.http_clients` enthält das HA-Netz `172.30.32.0/23`, damit eine geänderte
   Supervisor-Adresse die Anmeldung nicht aussperrt. Assumption: Das ist das Standardnetz von
   Home Assistant (Supervisor `172.30.32.2`). HTTPS zum Browser ist Sache von Home Assistant.
5. **Docker:** `docker-compose.yml` legt ein eigenes Netz `172.29.99.0/24` an und erlaubt nur
   dessen Gateway `172.29.99.1`. Needs verification: Ein Browser auf demselben Rechner erscheint
   im Container mit dieser Adresse. Sonst steht die richtige Adresse auf der Seite «Nur über
   HTTPS».
6. **Sicherheits-Kopfzeilen:**
   * HTML-Seiten bekommen eine strenge Content-Security-Policy: Skripte, Stile, Bilder,
     Formulare und Rahmen nur von Shareomat selbst, keine Plugins (`object-src 'none'`), kein
     fremdes `base`.
   * `'unsafe-inline'` für Skripte und Stile bleibt vorerst. Die Seiten verwenden eingebettete
     Handler (`onchange=…`) und Stilattribute. Fremde Skripte, Bilder und Verbindungen sperrt die
     Regel trotzdem.
   * Alle Antworten: `X-Frame-Options: SAMEORIGIN`, `frame-ancestors 'self'` (HA zeigt das Add-on
     im eigenen Rahmen), `nosniff`, `Referrer-Policy: same-origin`.
   * PDFs, Dokumente und Downloads behalten nur `frame-ancestors`, damit die Anzeige im Browser
     unverändert funktioniert.
   * Kein eigenes TLS und kein HSTS in Shareomat (E13). Beides macht der Proxy.

## Nicht Teil dieser Entscheidung

* Linux-Dienst, Neustartregel in Docker, Wiederherstellung in der Oberfläche, automatische
  Sicherung (weitere Teile von P11).
* `'unsafe-inline'` entfernen. Dafür müssten die eingebetteten Handler und Stile in Dateien
  wandern.

## Konsequenzen

* Wer Shareomat bisher direkt über `http://<rechner>:8099` von einem anderen Gerät benutzt hat,
  braucht HTTPS (Proxy oder Tailscale HTTPS) oder einen Eintrag in `web.http_clients`.
* Ein nativer Start ohne `web.bind` ist nur noch auf diesem Rechner erreichbar.
* Der Weg über HA Ingress bleibt gleich.

## Betroffene Dateien

* `shareomat/config.py` (`DEFAULT_WEB_BIND`, `WebConfig.bind`, `WebConfig.http_clients`,
  `_parse_web`), `shareomat/web/login.py` (`plain_http_allowed`), `shareomat/web/server.py`
  (`_HTML_CSP`, `WebServer(bind=)`), `main.py`
* `ha_addon/generate_runtime_config.py`, `Dockerfile`, `docker-compose.yml`,
  `config/leg_config.example.yaml`, `docs/local-setup.md`
* Tests: `tests/test_web_access_p11.py`
