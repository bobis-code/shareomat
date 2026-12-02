# ADR-0022: Die MQTT- und Emsomat-Verbindung der Installation gehört zur ersten LEG

## Status

Angenommen (29.11.2026). Zweiter Teil von Schritt P9 (Konzept 11.4, E17), erste Stufe. Gebaut in
0.6.44.

Verhältnis zu anderen ADRs:

* **ADR-0004, ADR-0005, ADR-0006:** Themen, Inhalte, Sparkplug-Gruppe, Node und Host-Kennung bleiben
  unverändert. Emsomat und HA merken nichts.
* **ADR-0007:** Die Live-Ebene bleibt getrennt von der Abrechnung. Neu ist nur, dass sie fest einer
  LEG gehört.
* **ADR-0017, ADR-0018:** Wie dort gehört das Bestehende der ursprünglichen LEG (der zuerst
  angelegten).

## Kontext

* E17 verlangt: Eine Verbindung gehört zu genau einer LEG, und die bestehende Verbindung bleibt
  unverändert.
* Bis 0.6.43 arbeiteten Prognose, Preise an Emsomat, Live-Ebene und HA-Discovery ohne gewählte
  LEG, also mit der ersten aktiven LEG.
* Wäre die erste LEG archiviert worden, hätte die Emsomat der Installation still die Preise und
  die Prognose einer anderen LEG bekommen.
* Die Live-Ebene lud ihre Messquellen nach jeder Änderung in der Oberfläche neu, in der LEG dieser
  Anfrage. Eine Änderung auf der Live-Seite einer anderen LEG hätte sie auf deren Quellen umgestellt.

## Entscheidung

1. **Die bestehende Verbindung gehört zur ursprünglichen LEG**
   (`community.original_leg_row_id`, normalerweise `leg-0001`). Das betrifft:
   * MQTT;
   * Sparkplug zu Emsomat;
   * das Relay;
   * WAN.
2. **Hintergrundaufgaben arbeiten fest in dieser LEG:**
   * die Konfiguration für Emsomat (`_first_leg_config`);
   * die Verbrauchsprognose, der Preisabruf und der Versand von `LEG/DemandForecast`,
     `LEG/ExportPrice` und `LEG/FeedInPrice`;
   * die HA-Discovery und das Entfernen alter Sensoren.
3. **Die Live-Ebene ist an diese LEG gebunden** (`LiveStatusService(leg_row_id=…)`). Jedes Lesen der
   Stammdaten geschieht in ihr, auch wenn eine Anfrage einer anderen LEG das Neuladen auslöst.
4. **Live-Seiten anderer LEGs zeigen keine Werte der ersten LEG.** Sie sagen: «Live-Energie gibt es
   vorerst nur für die zuerst angelegte LEG».
5. Ist die Datenbank noch nicht lesbar (vor dem Anlegen der Tabellen), gilt wie bisher die
   Standard-LEG.

## Offen: eigene Verbindungen für weitere LEGs (E17, zweite Stufe)

Noch nicht gebaut. Vor dem Bau zu klären:

* **Sparkplug:** Jede Emsomat wartet auf ihren Primary Host (`spBv1.0/STATE/<host_id>`, Vertrag
  Abschnitt 28.2). Eine zweite Sparkplug-Verbindung braucht eine eigene Host-Kennung, und die
  Emsomat jener LEG muss darauf eingestellt werden. Die bestehende Emsomat bleibt unberührt.
* **Broker:** Eine weitere LEG liegt meist in einem anderen Haus, also an einem anderen Broker
  (Broker-Profil je Verbindung, Konzept 11.4).
* **HA-MQTT:** ein eigenes Präfix je LEG (z. B. `shareomat-leg-0002`), eindeutig je Broker.
* **Live, Prognose, Relay und WAN** je LEG.
* Prüfen lässt sich das erst mit einer zweiten Emsomat. Assumption: Gebraucht wird es erst, wenn
  eine weitere LEG mit eigener Emsomat dazukommt.

## Konsequenzen

* Für die bestehende Installation ändert sich am Verhalten nichts. Mit einer LEG ist die
  ursprüngliche LEG die einzige.
* Mit mehreren LEGs bekommt die Emsomat der Installation nie Werte einer anderen LEG, auch nicht
  nach dem Archivieren der ersten.

## Betroffene Dateien

* `main.py` (`_first_leg_row_id`, `_first_leg_config`, `_run_coordinator_tasks`, `_setup_live`,
  `_publish_ha_discovery`)
* `shareomat/live/service.py` (`leg_row_id`), `shareomat/web/pages/live_energy.py`,
  `shareomat/web/templates/live_energy/overview.html`
* Tests: `tests/test_connection_first_leg_p9.py`
