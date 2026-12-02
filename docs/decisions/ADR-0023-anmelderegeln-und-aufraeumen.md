# ADR-0023: Anmelderegeln und tägliches Aufräumen der Login-Daten

## Status

Angenommen (29.11.2026). Umsetzung von E10 und Konzept 14.4 (Schritt P10, Rest nach ADR-0020).
Gebaut in 0.6.45.

Verhältnis zu anderen ADRs:

* **ADR-0020:** Der Schalter steht auf der Seite «Benutzer», mit denselben Rechten
  (`users.manage`).

## Kontext

* «Angemeldet bleiben» galt 30 Tage, ohne Grenze für die Zeit ohne Nutzung. Ein verlorenes oder
  weitergegebenes Gerät blieb damit bis zu 30 Tage angemeldet.
* Auf einem Server, der aus dem Internet erreichbar ist, soll «Angemeldet bleiben» abschaltbar
  sein (E10).
* Beendete Sitzungen und Login-Versuche blieben für immer in der Datenbank und damit in jeder
  Sicherung.

## Entscheidung

1. **«Angemeldet bleiben»** gilt höchstens 30 Tage und endet nach 7 Tagen ohne Nutzung
   (`REMEMBER_IDLE_DAYS`). Die normale Sitzung bleibt wie bisher: 12 Stunden, 30 Minuten ohne
   Nutzung.
2. **Schalter** auf der Seite «Benutzer»: «Angemeldet bleiben» erlauben oder abschalten.
   * Abgeschaltet zeigt die Anmeldeseite das Kästchen nicht. Eine Anmeldung ergibt dann immer
     eine normale Sitzung, auch wenn das Formular etwas anderes schickt.
   * Beim Abschalten werden alle so angemeldeten Geräte sofort abgemeldet.
   * Der Schalter liegt in `auth_state` (`allow_remember`, Standard: erlaubt) und steht im
     Änderungsprotokoll.
3. **Tägliches Aufräumen** beim Start und danach alle 24 Stunden, in einem eigenen Thread:
   * Sitzungen werden 30 Tage nach Ablauf oder Widerruf gelöscht.
   * Login-Versuche werden nach 90 Tagen gelöscht.
   * Das Änderungsprotokoll (`audit_events`) wird nie gelöscht. Dort stehen Anmeldungen,
     Passwortänderungen und Rechteänderungen.
   * Der letzte Lauf und wie viel er gelöscht hat, steht auf der Seite «Benutzer».
4. **Nach einer Wiederherstellung** sind alle Sitzungen ungültig. Das ist seit 0.6.32 so und
   bleibt.

## Nicht Teil dieser Entscheidung

* Zwei-Faktor-Anmeldung (später, vor allem für den Serverbetrieb).
* Die Sperrregeln bei Fehlversuchen bleiben unverändert (Konzept 14.4).

## Konsequenzen

* Wer sich mit «Angemeldet bleiben» angemeldet hat und das Gerät länger als 7 Tage nicht nutzt,
  muss sich neu anmelden.
* Die Datenbank wächst nicht mehr mit jeder Anmeldung. Die Sicherung enthält höchstens 90 Tage
  Login-Versuche.

## Betroffene Dateien

* `shareomat/database/auth.py` (`REMEMBER_IDLE_DAYS`, `remember_allowed`, `set_remember_allowed`,
  `prune_login_data`, `last_prune`), `shareomat/web/login.py`, `main.py`
  (`_prune_login_data_daily`)
* `shareomat/web/pages/users.py`, `shareomat/web/templates/users/list.html`,
  `shareomat/web/templates/auth/login.html`, `shareomat/web/templates/auth/first_login.html`
* Tests: `tests/test_login_rules_p10.py`
