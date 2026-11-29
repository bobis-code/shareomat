# ADR-0020: Benutzerverwaltung in der Oberfläche

## Status

Angenommen (29.11.2026). Ergänzt E3 (ADR-0017 Punkt 5) um die Verwaltung in der Oberfläche. Gebaut
in 0.6.42.

Verhältnis zu anderen ADRs:

* **ADR-0017:** Rollen und Prüfung bleiben, wie sie dort beschrieben sind. Neu ist, dass sich
  Konten und Rollen in der Oberfläche vergeben lassen. Der dort genannte Punkt «Schaltflächen
  ausblenden» ist für «Nur lesen» umgesetzt.
* **ADR-0007:** Das Teilnehmerportal ist davon getrennt und nicht betroffen.

## Kontext

* Seit 0.6.39 prüft Shareomat Rechte pro LEG. Ein zweites Konto liess sich aber nur direkt in der
  Datenbank anlegen.
* Wer eine LEG mitverwaltet, braucht ein eigenes Konto und ein eigenes Passwort. Der
  Installations-Admin soll dessen Passwort nicht kennen.

## Entscheidung

1. **Seite «Benutzer»** (System). Nur der Installations-Admin hat Zugang. Jede Änderung braucht
   das Passwort erneut (`users.manage`) und steht im Änderungsprotokoll.
2. **Konto anlegen mit Startpasswort:**
   * Der Admin gibt Benutzername, Anzeigename und ein Startpasswort ein. Es gelten die üblichen
     Passwortregeln.
   * Das Konto ist gekennzeichnet (`auth_users.password_change_required`, neue Spalte über
     `COLUMN_ADDITIONS`). Bis es ein eigenes Passwort gesetzt hat, führt jede Seite ausser «Mein
     Konto» und «Abmelden» auf «Mein Konto».
3. **Rolle pro LEG:** «kein Zugang», «LEG-Verwaltung», «Abrechnung» oder «Nur lesen»
   (`user_leg_roles`). Eine Änderung gilt ab der nächsten Seite, ohne neue Anmeldung.
4. **Installations-Admin ein und aus:** Danach wird das Konto abgemeldet, damit keine Sitzung die
   alten Rechte behält.
5. **Sperren statt löschen:** Ein gesperrtes Konto wird sofort abgemeldet und kann sich nicht
   anmelden. Sein Verlauf bleibt im Änderungsprotokoll. Entsperren geht jederzeit.
6. **Neues Startpasswort** durch den Admin: Das Konto wird abgemeldet und muss beim nächsten
   Anmelden wieder ein eigenes Passwort setzen.
7. **Schutz vor dem Aussperren:**
   * Das eigene Konto lässt sich auf dieser Seite nicht sperren, nicht zurückstufen und nicht
     zurücksetzen. Dafür gibt es «Mein Konto».
   * Der letzte aktive Installations-Admin behält immer seine Rechte und lässt sich nicht sperren.
8. **«Nur lesen» ohne Formulare:**
   * In einer LEG, in der das Konto nur lesen darf, zeigt jede Seite einen Hinweis «Nur lesen».
   * Formulare, die etwas ändern (`method="post"` im Inhaltsbereich), werden nicht angezeigt.
   * Der Server lehnt solche Anfragen ohnehin ab (403). Das Ausblenden dient der Übersicht, nicht
     der Sicherheit.

## Nicht Teil dieser Entscheidung

* **Einzeln zuteilbare Berechtigungen** für ein Konto ohne Installationsrechte (Daten exportieren,
  Bankverbindung, Absenderprofil wählen): folgen, wenn sie gebraucht werden.
* **Ausblenden bei «Abrechnung» und «LEG-Verwaltung»:** Formulare, die die Rolle nicht erlaubt,
  bleiben noch sichtbar. Beim Absenden kommt «Keine Berechtigung», und es wird nichts geändert.
* **Zwei-Faktor-Anmeldung:** eine spätere Erweiterung (E10).

## Konsequenzen

* Das bestehende Konto (Rolle `admin`, Installations-Admin) bleibt unverändert. Die neue Spalte
  hat für alle bestehenden Konten den Wert 0.
* Konten ohne Installationsrechte haben die Rolle `user`. Ihre Rechte kommen nur aus
  `user_leg_roles`.

## Betroffene Dateien

* `shareomat/database/schema.py` (`COLUMN_ADDITIONS`), `shareomat/database/auth.py`
* `shareomat/security/context.py`, `shareomat/security/permissions.py`, `shareomat/web/login.py`
* `shareomat/web/pages/users.py`, `shareomat/web/templates/users/list.html`,
  `shareomat/web/navigation.py`, `shareomat/web/server.py`
* `shareomat/web/rendering.py`, `shareomat/web/templates/base.html`, `shareomat/web/static/app.css`,
  `shareomat/web/templates/account/view.html`
* Tests: `tests/test_users_admin_p10.py`
