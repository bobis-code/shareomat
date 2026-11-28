# ADR-0015: Messdaten in metering.db, Freigabesperre mit Revisionszählern

## Status

Angenommen (28.11.2026). Gebaut in 0.6.37 (Schema 20, Schritt P5 des Umbaus nach ADR-0012).

Verhältnis zu anderen ADRs:

* **ADR-0012:** setzt Punkt 4 (Daten nach Art getrennt), Punkt 7 (Freigabesperre pro LEG) und
  Punkt 15 (Sicherung) für die Messdaten um. Bei Punkt 7 gibt es eine Abweichung auf Zeit (siehe
  Entscheidung 3).
* **ADR-0014:** Die Migration 18 → 19 bleibt unverändert. Ihr Ziel ist jetzt eingefroren
  (`migration19/schema19.py`), damit ein Sprung von 0.6.35 auf eine spätere Version
  18 → 19 → 20 durchläuft.

## Kontext

* Bis Schema 19 lagen die SDAT-Lieferungen in `shareomat.db`.
* Die Freigabe einer Abrechnung brach bei **jedem** Schreibzugriff auf `shareomat.db` ab (B18),
  auch bei einer Login-Sitzung.
* Eine Abrechnung las die Werte eines Monats viermal und zerlegte sie jedes Mal neu. Laut Messung
  waren das rund 70 % der Rechenzeit ohne Messwert-Kopie.
* Ein Import von SDAT-Dateien aus einem Ordner fehlte (B22).

## Entscheidung

1. **`metering.db` neben `shareomat.db`** enthält:
   * `sdat_documents` und `sdat_series` wie geliefert;
   * `metering_revisions`, einen Zähler je CommunityID, den Trigger bei jedem gespeicherten
     Dokument und jeder Reihe erhöhen.

   Die Datei wächst nur, nichts wird überschrieben oder gelöscht. Sie verweist auf nichts in
   `shareomat.db`.
2. **Migration 19 → 20, selbstprüfend:**
   * Geprüfte Kopie von `shareomat.db`.
   * Neue `metering.db` in `migration/<Zeit>-schema20/`.
   * Vergleich jeder Zeile und jeder Spalte, dazu `integrity_check`.
   * Erst dann wird die Datei an ihren Platz gestellt, und die SDAT-Tabellen werden aus
     `shareomat.db` entfernt (Schema 20, `VACUUM`).
   * Bricht ein Start dazwischen ab, wiederholt der nächste Start die Migration. Eine liegen
     gebliebene `metering.db` wird zur Seite gelegt (`.leftover-<Zeit>`).
   * Bei einer Abweichung: Wartungsmodus, `shareomat.db` unverändert.
3. **Freigabesperre:**
   * `communities.data_revision` steigt über Trigger bei jeder Änderung an Teilnehmern,
     Mitgliedschaften, Messpunkten, Zuordnungen, Verträgen, Vertragszuordnungen und
     Einstellungen der LEG. Dazu kommen der bestätigte LEG-Start, die CommunityID und die
     EIC-Nummer.
   * Logins, Abrechnungsläufe, Belege und das Protokoll zählen nicht.
   * Die Freigabe liest beide Zähler vor der Nachrechnung. Ein zweites Mal liest sie sie,
     während `shareomat.db` und `metering.db` zum Schreiben reserviert sind. Jede Abweichung
     verweigert die Freigabe.
   * **Abweichung auf Zeit:** Bis zur LEG-Wahl in der Oberfläche (P8) zählt die Freigabe die
     Revisionen aller CommunityIDs zusammen. Jede neue Lieferung bricht also eine laufende
     Freigabe ab, auch eine Lieferung einer anderen LEG. Bei einer LEG pro Installation macht
     das keinen Unterschied.
4. **Jede Abrechnung zerlegt jede gespeicherte Reihe nur einmal.** Der Zwischenspeicher gilt
   für eine Berechnung (`load_official_values(decoded=…)`). Die gelieferten Texte bleiben
   unverändert.
5. **Referenzprüfung über die Dateien:** Jede Quelldatei eines freigegebenen Laufs muss in
   `metering.db` stehen.
   * Beim Start: sonst eine dauernde Warnung.
   * Bei jeder Sicherung und Wiederherstellung: sonst wird nichts geschrieben.
6. **Sicherung beider Dateien (aus P6 vorgezogen):**
   * Erst wird `shareomat.db` kopiert, danach `metering.db`. Beide Kopien sind geprüft.
   * Beide Dateien stehen im Manifest und durchlaufen die Wiederherstellungsprobe.
   * Eine Sicherung ab Schema 20 ohne `metering.db` wird bei der Wiederherstellung
     abgewiesen. Ältere Sicherungen enthalten die Messdaten in `shareomat.db`; der nächste Start
     migriert sie.

   Ohne diesen Schritt hätte die Sicherung ab P5 die Messdaten nicht mehr enthalten.
7. **Ordnerimport:** `python -m shareomat.import_sdat <Ordner>` liest SDAT-Dateien, zum
   Beispiel aus der Rohdatenablage.
   * Es gelten dieselben Prüfungen wie beim Swisseldex-Empfang.
   * Keine Datei wird zweimal eingelesen.
   * Die Dateien werden nur gelesen.

## Konsequenzen

* Die Revisionszähler liegen in Triggern. Eine neue abrechnungsrelevante Tabelle braucht ihre
  eigenen Trigger in `shareomat/database/schema.py`.
* `coordinator.db` bleibt getrennt. Prognosen und Preise sind neu berechenbar und gehören nicht in
  die Sicherung.
* Die Lastmessung auf dem HA-Host (P12) misst die Wirkung von Entscheidung 4.

## Betroffene Dateien

* `shareomat/database/metering.py`, `shareomat/database/migration20.py`,
  `shareomat/database/migration19/schema19.py`, `shareomat/database/schema.py`,
  `shareomat/database/sqlite.py`
* `shareomat/database/sdat_store.py`, `shareomat/database/billing.py`,
  `shareomat/database/backup.py`
* `shareomat/import_sdat.py`, `main.py`
* `tests/test_metering_p5.py`
