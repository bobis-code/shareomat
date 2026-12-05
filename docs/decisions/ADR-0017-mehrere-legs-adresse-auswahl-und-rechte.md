# ADR-0017: Mehrere LEGs in der Oberfläche: Adresse, Auswahl und Rechte

## Status

Angenommen (28.11.2026). Umsetzung der Entscheide E2 und E3 des Umbaus nach ADR-0012
(Schritte P8a bis P8c). Gebaut in 0.6.39.

Verhältnis zu anderen ADRs:

* **ADR-0012 Punkt 1:** Hier werden Adresse, LEG-Auswahl und Rechte pro LEG umgesetzt.
* **ADR-0016:** Die Seite «Verbindungen» bleibt eine Seite der Installation. Ein Swisseldex-Konto
  je LEG, SMTP-Profile je LEG und die Freigabesperre je LEG folgen mit P8d.
* **ADR-0007:** Das Teilnehmerportal ist davon nicht betroffen.

## Kontext

* Seit Schema 19 trägt jede Tabelle einer LEG die LEG mit (`community_id`). Die Oberfläche und die
  Datenbankfunktionen arbeiteten aber noch immer mit der ersten LEG.
* Wer mehrere LEGs verwaltet, muss sehen und wählen können, in welcher LEG er arbeitet. Eine Aktion
  darf nie unbemerkt in einer anderen LEG landen.
* Eine Installation mit nur einer LEG soll sich nicht verändern: gleiche Adressen, gleiche Menüs.

## Entscheidung

1. **Die LEG einer Anfrage steht in der Adresse:** `/leg/<kennung>/…`, z. B.
   `/leg/leg-0002/participants`.
   * Der Webserver liest die Kennung, entfernt sie aus dem Pfad und legt die LEG für die Dauer der
     Anfrage fest (`shareomat/leg_context.py`, eine Kontextvariable).
   * Jede Datenbankfunktion findet ihre LEG über `current_community_row_id()`. Ohne gewählte LEG
     gilt die erste nicht archivierte LEG.
   * Eine unbekannte oder archivierte Kennung ergibt «nicht gefunden» (404).
   * Links tragen `/leg/<kennung>` nur, wenn die Installation mehr als eine LEG hat. Mit einer LEG
     bleiben alle Adressen wie bisher.
   * Seiten der ganzen Installation (Einstellungen, Verbindungen, LEGs, Externe Daten, Apps,
     Konto, Anmeldung) bekommen nie eine LEG in die Adresse (`INSTALLATION_ROUTES`).
2. **Daten einer fremden LEG sind über eine Nummer nicht erreichbar.** Abrechnungsläufe, Belege,
   Mitteilungen, Live-Messquellen und Vertragsversionen werden mit Nummer *und* LEG gesucht. Eine
   Nummer aus einer anderen LEG ergibt «nicht gefunden».
3. **LEG-Auswahl oben**, sobald es mehr als eine LEG gibt. Sie zeigt nur die LEGs, die der
   angemeldete Benutzer öffnen darf, und führt beim Wechsel auf dieselbe Seite der anderen LEG.
   *Ersetzt durch ADR-0032 Punkt 6 (05.12.2026): Die Auswahl erscheint auch mit einer LEG.*
4. **Seite «LEGs»** (System): LEG anlegen, archivieren und zurückholen.
   * Die Kennung (`leg-0001`, `leg-0002`, …) vergibt Shareomat. Sie wird nie wiederverwendet, auch
     nicht nach dem Löschen einer LEG (fortlaufende Nummer der Datenbank).
   * Eine CommunityID darf nur zu einer LEG gehören. Die letzte aktive LEG lässt sich nicht
     archivieren.
   * Anlegen und Archivieren brauchen das Passwort erneut (`legs.manage`) und stehen im
     Änderungsprotokoll.
5. **Rechte pro LEG (E3):**

   | Rolle | Berechtigungen |
   |---|---|
   | Installations-Admin | alles, in jeder LEG und auf allen Seiten der Installation |
   | LEG-Verwaltung (`leg_admin`) | einsehen; Stammdaten, Verträge, Messdaten; Abrechnung freigeben; Rechnungen, Zahlungen, Auszahlungen |
   | Abrechnung (`billing`) | einsehen; Abrechnung freigeben; Rechnungen, Zahlungen, Auszahlungen |
   | Nur lesen (`read_only`) | einsehen |

   * Die Rolle gilt je LEG (`user_leg_roles`). Ein Benutzer kann in einer LEG «LEG-Verwaltung» und
     in einer anderen «Nur lesen» sein.
   * Die Berechtigungen der ganzen Installation hat nur der Installations-Admin: System
     konfigurieren, Sicherung, Rohdatensicherung, Zugangsdaten, LEGs, Bankverbindung
     (`INSTALLATION_PERMISSIONS`).
   * Geprüft wird bei **jeder** Anfrage auf dem Server (`login.gate`), mit der LEG der Anfrage.
     Seiten der Installation werden ohne LEG geprüft und stehen deshalb nur dem
     Installations-Admin offen.
   * Ein Benutzer ohne Installationsrechte sieht im Menü nur Seiten einer LEG. Öffnet er eine Seite
     ohne LEG in der Adresse und gehört ihm die erste LEG nicht, wird er auf seine erste LEG
     weitergeleitet.
   * Bestehende Administratoren (Rolle `admin`) behalten alle Rechte.

## Nicht Teil dieser Entscheidung

* **Benutzerverwaltung in der Oberfläche:** Benutzer anlegen und ihnen Rollen pro LEG geben ist
  noch nicht möglich. Bis dahin gibt es nur den Installations-Admin. Die Prüfung ist trotzdem
  schon für alle Rollen aktiv.
* **Einzeln zuteilbare Berechtigungen** (Daten exportieren, Bankverbindung, Zugangsdaten für einen
  Benutzer ohne Installationsrechte): folgen mit der Benutzerverwaltung.
* **Schaltflächen ausblenden:** Ein Benutzer mit «Nur lesen» sieht Formulare und Schaltflächen
  noch. Beim Absenden erhält er «Keine Berechtigung» (403), es wird nichts geändert.

## Konsequenzen

* Eine Installation mit einer LEG funktioniert wie bisher. Das prüfen die bestehenden Tests
  unverändert.
* Hintergrundaufgaben ohne Anfrage (Swisseldex-Empfang, MQTT) arbeiten weiterhin mit der ersten
  LEG, bis P8d bzw. P9 sie je LEG zuordnen.
* Die Freigabesperre (ADR-0015) zählt den Stand der Messdaten noch über alle LEGs. Eine neue
  Messdatei einer LEG kann deshalb die Freigabe in einer anderen LEG anhalten. Sie muss dann neu
  berechnet werden. Das ist vorsichtig, nicht falsch. Die Trennung je LEG folgt mit P8d.

## Betroffene Dateien

* `shareomat/leg_context.py`
* `shareomat/database/community.py` (`current_community_row_id`, `list_legs`,
  `leg_row_id_by_key`, `create_community`)
* `shareomat/web/server.py` (`_leg_scope`), `shareomat/web/navigation.py`
  (`INSTALLATION_ROUTES`, `url_for`, `nav_groups_for`), `shareomat/web/rendering.py`,
  `shareomat/web/templates/components/topbar.html`
* `shareomat/web/pages/legs.py`, `shareomat/web/templates/legs/list.html`
* `shareomat/security/permissions.py`, `shareomat/security/context.py`,
  `shareomat/web/login.py`, `shareomat/database/auth.py`
* `shareomat/database/invoicing.py`, `shareomat/database/contract_notices.py`,
  `shareomat/database/live_sources.py`, `shareomat/database/contract_versions.py`
* Tests: `tests/test_multi_leg_p8a.py`, `tests/test_leg_roles_p8c.py`
