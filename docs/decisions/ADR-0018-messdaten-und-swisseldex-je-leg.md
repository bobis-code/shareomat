# ADR-0018: Messdaten und Swisseldex-Empfang je LEG

## Status

Angenommen (29.11.2026). Umsetzung von E4 des Umbaus nach ADR-0012 (Schritt P8d). Gebaut in 0.6.40.

Verhältnis zu anderen ADRs:

* **ADR-0008, ADR-0015:** Die Regeln für den Import und die Freigabesperre bleiben. Neu ist, dass
  sie je LEG gelten.
* **ADR-0010:** Es bleibt ein Netzwerkspeicher pro Installation. Eine weitere LEG schreibt in einen
  eigenen Unterordner.
* **ADR-0016:** Die Seite «Verbindungen» zeigt Swisseldex je LEG.
* **ADR-0017:** Die dort als offen genannte Trennung der Freigabesperre je LEG ist hier umgesetzt.

## Kontext

* `metering.db` speichert die gelieferten Kennungen (CommunityID, Messpunkt), keinen Verweis auf
  eine LEG (ADR-0015). Die Abrechnung verbindet beides.
* Bis 0.6.39 galt als CommunityID der LEG die eine CommunityID aller importierten Lieferungen. Mit
  zwei LEGs gibt es zwei. Die Regel fand dann keine mehr, und der Import der Messdaten hätte für
  beide LEGs gestoppt.
* Die Freigabesperre zählte die Lieferungen aller LEGs zusammen.
* Es gab nur einen Swisseldex-Empfang, aus den Add-on-Optionen.

## Entscheidung

1. **CommunityID einer LEG:**
   * **Eine LEG in der Installation:** unverändert. Es gilt die eine CommunityID aller importierten
     Lieferungen. Diese Regel ist seit 0.6.11 mit den echten Daten im Betrieb.
   * **Mehrere LEGs:** die CommunityID, unter der die eigenen Messpunkte der LEG in importierten
     E66-Lieferungen vorkommen.
     * Kommen sie unter mehreren vor, entscheidet die bei der LEG erfasste CommunityID, sofern sie
       eine davon ist. Sonst hat die LEG keine, und der Import meldet das wie bisher.
     * Die Regel steht an einer Stelle (`sdat_store.established_in`). Import, Messwerte,
       Monatslieferung, Datenende und Freigabesperre lesen sie alle von dort.
2. **Freigabesperre je LEG:** Verglichen wird der Zählerstand der CommunityID dieser LEG, zusammen
   mit der CommunityID selbst. Hat die LEG noch keine, zählen alle Lieferungen, damit auch ihre
   erste Lieferung bemerkt wird. Eine Lieferung einer anderen LEG hält die Freigabe nicht mehr an.
3. **Ein Swisseldex-Konto je LEG (E4):**
   * **Die ursprüngliche LEG** (die zuerst angelegte, normalerweise `leg-0001`) behält alles:
     * die Add-on-Optionen,
     * den Empfangsordner `state/swisseldex`,
     * den Unterordner der Rohdatensicherung,
     * das Geheimnis `swisseldex.password`.

     Ist sie archiviert, startet ihr Empfang nicht.
   * **Jede weitere aktive LEG** wird nur unter «Verbindungen» eingerichtet und hat ihr eigenes:
     * Geheimnis `swisseldex.password.<kennung>`,
     * Empfangsordner `state/swisseldex-<kennung>`,
     * Unterordner `<unterordner>/<kennung>` der Rohdatensicherung,
     * Zeitplan (unter «Externe Daten»).

     Ihr Empfang importiert in ihre LEG. Die Add-on-Optionen gelten für sie nie.
   * Jeder Empfang arbeitet für sich. Fällt einer aus, laufen die anderen weiter. Warnungen einer
     weiteren LEG tragen deren Kennung.
4. **Sicherung:** Originale einer weiteren LEG ohne geprüfte Kopie liegen in der Sicherung unter
   `originals/<kennung>/`. Die der ursprünglichen LEG liegen wie bisher unter `originals/`.
5. **Ordnerimport:** `python -m shareomat.import_sdat <ordner> --leg <kennung>`. Ohne `--leg` gehen
   die Dateien in die ursprüngliche LEG.

## Nicht Teil dieser Entscheidung

* **Eine Lieferung mit mehreren CommunityIDs:** Gelangt eine Datei an zwei Konten, importiert sie
  nur die LEG, die sie zuerst einliest. Eine Datei steht in `metering.db` nur einmal und mit einer
  CommunityID.
  Assumption: Nach E4 hat jede LEG ihr eigenes Konto und erhält nur ihre Dateien. Mit echten
  Lieferungen an zwei Konten ist das noch nicht geprüft.
* **SMTP-Profile je LEG (E5):** folgen in einem eigenen Schritt. Bis dahin versenden alle LEGs über
  die eine SMTP-Verbindung der Installation. Zahlungsprofil und E-Mail-Vorlagen gelten schon je LEG.
* **MQTT und Emsomat je LEG:** P9.

## Konsequenzen

* Eine Installation mit einer LEG verhält sich wie bisher. Einzige Änderung: Die Freigabesperre
  zählt nur noch Lieferungen der eigenen CommunityID. Eine abgewiesene Datei (ohne CommunityID)
  hält eine Freigabe deshalb nicht mehr an.
* Ordner, Rohdatensicherung und Geheimnis der bestehenden LEG bleiben unverändert.
* Eine Sicherung mit Originalen einer weiteren LEG lässt sich mit einer älteren Version nicht
  wiederherstellen (unbekannter Eintrag). Das ist vorsichtig und gewollt.

## Betroffene Dateien

* `shareomat/database/sdat_store.py` (`established_in`, `established_community_id`,
  `leg_metering_revision`), `shareomat/database/billing.py` (`_basis_revisions`),
  `shareomat/database/metering.py`
* `shareomat/database/community.py` (`original_leg_row_id`),
  `shareomat/database/connection_settings.py`, `shareomat/secret_store.py`
* `main.py` (`_setup_swisseldex`, `_setup_further_swisseldex`, `_swisseldex_importer`,
  `_raw_backup_guard`), `shareomat/core/collector/raw_backup.py`, `shareomat/web/state.py`
* `shareomat/database/backup.py`, `shareomat/web/pages/settings.py`, `shareomat/import_sdat.py`
* `shareomat/web/pages/connections.py`, `shareomat/web/pages/external_data.py` und ihre Vorlagen
* Tests: `tests/test_metering_per_leg_p8d.py`, `tests/test_swisseldex_per_leg_p8d.py`
