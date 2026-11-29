# ADR-0019: E-Mail-Absender je LEG (Absenderprofile)

## Status

Angenommen (29.11.2026). Umsetzung von E5 des Umbaus nach ADR-0012 (Schritt P8e). Gebaut in 0.6.41.

Verhältnis zu anderen ADRs:

* **ADR-0011:** Der Versand selbst bleibt gleich: nur auf Knopfdruck, nach der Vorschau. Neu ist,
  über welches Postfach eine LEG versendet.
* **ADR-0016:** Die SMTP-Verbindung auf «Verbindungen» bleibt, mit ihrer Rangfolge. Sie ist das
  Standardprofil der Installation.

## Kontext

* Bis 0.6.40 versendeten alle LEGs über die eine SMTP-Verbindung der Installation.
* E5 verlangt:
  * SMTP-Profile pro LEG, optional ein Standardprofil der Installation;
  * mehrere LEGs dürfen ein Profil teilen;
  * der verwendete Absender ist beim Versand sichtbar;
  * die Einrichtung geht auch über die Weboberfläche.

## Entscheidung

1. **Standardprofil der Installation:** die bisherige SMTP-Verbindung (Add-on-Option,
   Konfigurationsdatei oder «Verbindungen»). Eine LEG ohne Wahl versendet darüber. Eine
   Installation ohne weitere Profile verhält sich deshalb wie bisher.
2. **Weitere Absenderprofile** unter «Verbindungen → Absender je LEG».
   * Jedes Profil hat einen Namen und dieselben Felder wie die SMTP-Verbindung. Geprüft wird
     gleich.
   * Die Kennung (`smtp-01`, `smtp-02`, …) vergibt Shareomat.
   * Die Einstellungen liegen in `installation_settings` (`smtp_profile.<kennung>.<feld>`).
   * Das Passwort liegt im Geheimnisspeicher (`smtp.password.<kennung>`), nie in der Datenbank
     oder der Sicherung. «Zugangsdaten sichern» nimmt es mit.
   * Ein Passwort ändern verlangt das Passwort erneut (`secrets.change`) und steht im
     Änderungsprotokoll, ohne Wert.
3. **Wahl je LEG:** die LEG-Einstellung `smtp_profile` (leer = Standardprofil). Mehrere LEGs
   dürfen dasselbe Profil wählen. Ein verwendetes Profil lässt sich nicht löschen.
4. **Kein stiller Wechsel des Postfachs:** Fehlt das gewählte Profil, versendet die LEG nichts.
   In der Vorschau steht beim Absender «Profil … fehlt». Shareomat weicht nie auf ein anderes
   Postfach aus.
5. **Sichtbar vor dem Versand:** Jede Vorschau zeigt «Von: Name <adresse> (Profil)». Das gilt für
   Beleg, Sammelversand, Willkommens-E-Mail und Vertragsmitteilung. Die Seite «E-Mail-Vorlagen»
   einer LEG nennt das Profil, und ihr «Test senden» geht über dieses Profil. Das ist die
   Verbindungsprüfung.
6. **Eine Stelle:** `shareomat.database.smtp_profiles.sender_for_current_leg()` bestimmt das Postfach.
   Alle Versandwege lesen es dort.

## Nicht Teil dieser Entscheidung

* **Profile aus der Konfigurationsdatei** (`smtp.profiles.<name>`, Konzept 14.6): noch nicht. Es
  gibt sie nur in der Weboberfläche.
* **Wer das Profil einer LEG wählt:** vorerst nur der Installations-Admin, auf der Seite
  «Verbindungen». Eine Wahl durch die LEG-Verwaltung folgt mit der Benutzerverwaltung.

## Konsequenzen

* Bestehende Installationen versenden unverändert über das Standardprofil.
* Die Hinweise «E-Mail-Versand nicht eingerichtet» nennen jetzt «System → Verbindungen» neben den
  Add-on-Optionen.

## Betroffene Dateien

* `shareomat/database/smtp_profiles.py` (neu), `shareomat/database/setting_keys.py`,
  `shareomat/secret_store.py`, `shareomat/security/permissions.py`
* `shareomat/web/pages/connections.py`, `shareomat/web/templates/connections/edit.html`,
  `shareomat/web/templates/connections/smtp_profile_fields.html`
* Versand: `shareomat/web/pages/invoices.py`, `checklist.py`, `contract.py`, `email_templates.py`,
  `shareomat/web/rendering.py` (`mail_sender`) und die Vorschau-Vorlagen
* Tests: `tests/test_smtp_profiles_p8e.py`
