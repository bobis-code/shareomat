# Shareomat + Emsomat — Abrechnung und Steuerung für Schweizer LEG-Gemeinschaften

Hallo zusammen

Ich möchte zwei Projekte vorstellen, an denen ich seit einiger Zeit arbeite und die zusammen ein gemeinsames Ziel verfolgen: lokal produzierten Strom nicht nur abzurechnen, sondern auch möglichst sinnvoll vor Ort zu nutzen.

## Shareomat

Shareomat ist eine Software zur Verwaltung und Abrechnung von Schweizer LEG (ZEV und vZEV sind geplant). Sie läuft als Home-Assistant-Add-on oder eigenständig mit Docker und eigener Weboberfläche und wird zurzeit mit einer echten LEG erprobt. Entstanden ist das Projekt, weil ich keine wirklich schlanke Lösung gefunden habe, die zu meinem Anwendungsfall passt.

Der Fokus liegt auf dem Wesentlichen:

- offizielle SDAT-Messdaten des Netzbetreibers über den Swisseldex Datahub automatisch abholen, prüfen und aufbewahren
- die Aufteilung des Netzbetreibers zwischen LEG-Energie und Netzbezug übernehmen
- nachvollziehbare Monatsabrechnungen erstellen, prüfen und freigeben
- Rechnungen und Gutschriften mit Schweizer QR-Zahlteil, Versand per E-Mail oder Papier, Zahlungen und Mahnungen
- Gemeinschaft, Teilnehmer, Messpunkte und Verträge über eine eigene Weboberfläche verwalten, auch für mehrere LEG
- Benutzer mit Rollen, Sicherung und Wiederherstellung, Datenexport, Automatik mit einem Schalter je Schritt
- amtliche Referenzdaten zur Information abrufen: ElCom-Tarife, BFE-Referenzmarktpreis, SNB-Wechselkurse und optional ENTSO-E-Day-Ahead-Preise
- LEG-Verträge und Beitrittserklärungen verwalten

Neu hinzugekommen ist eine eigene Vertragsverwaltung: Der LEG-Gesellschaftsvertrag wird aus den hinterlegten Daten und Vertragsparametern erzeugt und versioniert. Grundlage für die Struktur ist unter anderem der Mustervertrag von lokalerstrom.ch.

Preis- und Vertragsänderungen werden dabei nicht einfach rückwirkend überschrieben: Vertragsversionen, Gültigkeitszeiträume und die vereinbarten Ankündigungsfristen werden berücksichtigt. Neue Teilnehmer erhalten eine separate Beitrittserklärung zum jeweils gültigen Gesellschaftsvertrag.

Shareomat stellt ausserdem LEG-Preise und eine Verbrauchsprognose über MQTT bereit. Darüber kann Emsomat die Informationen optional verwenden.

GitHub: github.com/bobis-code/shareomat

## Emsomat

Emsomat ist eine Home-Assistant-Integration für intelligentes Energiemanagement im eigenen Haus.

Sie koordiniert beispielsweise Wärmepumpe, Batteriespeicher, Elektroauto und weitere Verbraucher anhand von Solarproduktion, Strompreis, Batteriestand und Zeitvorgaben.

Statt vieler starrer Regeln wie:

„Wenn PV > 2'000 W, dann einschalten"

bewertet Emsomat laufend die verfügbaren Zeitfenster. Geräte können entsprechend ihrer Aufgabe darauf reagieren und ihren Verbrauch möglichst sinnvoll verschieben.

Emsomat kann dabei über das eigene Haus hinausblicken: Über eine optionale Marktanbindung (kein echter Energiehandel, sondern reiner Informationsaustausch) können mehrere Emsomat-Installationen innerhalb einer Gemeinschaft austauschen, ob aktuell lokaler Überschuss oder Bedarf vorhanden ist.

Dieser Marktzustand der Nachbarschaft kann neben Netzstrom und eigener PV als zusätzliche Information in die Steuerung einfliessen.

## Wie beide zusammenspielen

Die beiden Projekte haben bewusst unterschiedliche Aufgaben:

Shareomat verwaltet und rechnet ab. Emsomat optimiert den Verbrauch.

Damit soll nicht nur nachträglich berechnet werden, wie viel Strom innerhalb der LEG geteilt wurde. Emsomat kann bereits bei der Verbrauchssteuerung berücksichtigen, wann innerhalb der Gemeinschaft voraussichtlich lokale Energie verfügbar ist.

Die formelle Seite des Energieteilens – Teilnehmer, Messpunkte, Messdaten, Verträge und Abrechnung – bleibt bei Shareomat.

Emsomat verändert diese Abrechnung nicht. Es versucht vielmehr, Verbraucher im Haus so zu steuern, dass lokal verfügbare Energie möglichst sinnvoll genutzt werden kann.

Die Verbindung erfolgt über MQTT.

Shareomat kann LEG-Preise und eine 15-Minuten-Verbrauchsprognose für die Gemeinschaft veröffentlichen. Emsomat kann diese Daten als zusätzlichen Kontext für seine eigene Berechnung verwenden.

Dabei bleibt Emsomat unabhängig: Fehlen Shareomat-Daten oder sind sie veraltet, arbeitet Emsomat mit seiner lokalen Logik weiter.

Die Schnittstelle ist bewusst einseitig:

Shareomat liefert Informationen an Emsomat – Shareomat erteilt keine Steuerbefehle an Geräte.

GitHub: github.com/bobis-code/Emsomat

---

Beide Projekte befinden sich in der Beta-Phase und werden von mir nebenbei weiterentwickelt. Shareomat steht zurzeit unter einer Closed-Beta-Lizenz.

Feedback und Tester sind sehr willkommen – besonders von Leuten mit PV-Anlage, Batteriespeicher und/oder einer bestehenden oder geplanten LEG/ZEV.

Fehler, Ideen und Verbesserungsvorschläge am liebsten direkt als GitHub Issue im jeweiligen Repository.
