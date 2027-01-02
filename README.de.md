[English documentation](README.md)

*Bitte vergebe einen* :star: *falls du diese Integration nützlich findest!* :blush:

# Manuelle Energiemessung

<p align="center">
  <img
    src="custom_components/manual_energy_metering/frontend/icons/banner.png"
    alt="Banner der Manuellen Energiemessung"
    width="100%"
    style="display: block; width: 100%; background-color: #ffffff;"
  >
</p>

[![Im Katalog des Home-Assistant-Marketplace gelistet](https://img.shields.io/badge/Marketplace-Im%20Katalog-2e7d32?logo=homeassistant&logoColor=white)](https://github.com/hacs/default/pull/10483#event-33597710680)
[![Gemeldete Home-Assistant-Installationen](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fanalytics.home-assistant.io%2Fcustom_integrations.json&query=%24.manual_energy_metering.total&label=Nutzung&suffix=%20Installationen&logo=homeassistant&logoColor=white&cacheSeconds=15600)](https://analytics.home-assistant.io/integrations/)
[![Release](https://img.shields.io/github/v/release/jan-brinkmann/ha-manual-energy-metering?label=release)](https://github.com/jan-brinkmann/ha-manual-energy-metering/releases/latest)
![GitHub commits since latest release](https://img.shields.io/github/commits-since/jan-brinkmann/ha-manual-energy-metering/latest)
[![Commit activity](https://img.shields.io/github/commit-activity/m/jan-brinkmann/ha-manual-energy-metering)](https://github.com/jan-brinkmann/ha-manual-energy-metering/commits/main)
[![Validate](https://github.com/jan-brinkmann/ha-manual-energy-metering/actions/workflows/validate.yml/badge.svg)](https://github.com/jan-brinkmann/ha-manual-energy-metering/actions/workflows/validate.yml)

`Manuelle Energiemessung` ist eine benutzerdefinierte Integration für Home
Assistant. Sie richtet sich an Home-Assistant-Nutzer, die ihre Zähler aus
unterschiedlichen Gründen nicht mit einem Lesegerät ausstatten können, das die
Zählerstände automatisch für Home Assistant verfügbar macht.

In einer englischsprachigen Home-Assistant-Oberfläche wird die Integration als
**Manual Energy Metering** angezeigt.

## Kernfunktionen

- Mehrere unabhängige manuelle Zähler mit jeweils eigener Sensorentität und
  Langzeitstatistik anlegen.
- Datierte Zählerstände eintragen, bearbeiten und löschen, auch zwischen
  vorhandenen historischen Zählerständen.
- Den Verbrauch linear zu Stundenwerten für das Energy Dashboard von Home
  Assistant interpolieren.
- Zählerstände in der Einheit des realen Zählers erfassen und den Verbrauch
  im Energy Dashboard in einer anderen Einheit anzeigen, etwa `m³` bei der
  Ablesung und `kWh` im Dashboard.
- Lücken schließen oder über Jahre und Jahrzehnte handschriftlich oder in
  Tabellen geführte Aufzeichnungen übernehmen.
- Zählerstände über eine kompakte Dashboard-Karte eintragen, optional mit
  Fotoerkennung durch ein externes Vision-LLM.
- Zähler als CSV-Dateien exportieren und importieren, einschließlich kompatibler
  Historien aus anderen Home-Assistant-Integrationen.

## Unterstützte Zähler

| Zählertyp | Einheiten | Anwendungsbeispiele
| --- | --- | --- |
| Strom | `cal`, `Gcal`, `GJ`, `GWh`, `J`, `kcal`, `kJ`, `kWh`, `Mcal`, `MJ`, `mWh`, `MWh`, `thm`, `TWh`, `Wh` | Hauptstromzähler für Bezug und/oder Einspeisung, PV-Erzeugung |
| Gas | `CCF`, `ft³`, `L`, `MCF`, `m³` sowie alle Stromeinheiten aus der Tabelle | Gasheizung, Fernwärmestation |
| Wasser | `CCF`, `ft³`, `gal`, `L`, `MCF`, `m³` | Hauptwasserzähler, Gartenwasserzähler |
| Fahrzeug | `km`, `d`, `L`, `€`, `L/100 km`, `€/L` | Tankvorgänge eines Autos mit Verbrennungsmotor |

`gal` bezeichnet US-Gallonen und `thm` US-Therms.

Die Messwerte bleiben im `.storage`-Verzeichnis von Home Assistant erhalten.

<!-- ha-marketplace:exclude-start -->

## Installation

### Marketplace

Der Marketplace ist direkt in Home Assistant integriert. Du kannst **Manual
Energy Metering** ohne GitHub-Konto aus dem Standardkatalog installieren.

[![Manual Energy Metering im Marketplace öffnen](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=jan-brinkmann&repository=ha-manual-energy-metering&category=integration)

1. Öffne als Administrator **Einstellungen > Marketplace** und lies und bestätige
   den Hinweis zu Community-Inhalten, wenn er angezeigt wird.
2. Suche nach **Manual Energy Metering**, öffne den Treffer und wähle
   **Installieren**. Bestätige die Version im Installationsdialog.
3. Falls Home Assistant unter **Einstellungen > System > Reparaturen** einen
   Neustart anfordert, starte vor dem Einrichten der Zähler neu.

[Marketplace-Dokumentation](https://www.home-assistant.io/integrations/marketplace/)

### Alternative: Manuelle Installation über GitHub

1. Öffne auf GitHub die Seite **Releases** dieses Repositorys.
2. Lade unter dem neuesten Release das Archiv **Source code (zip)** herunter und
   entpacke es.
3. Kopiere aus dem entpackten Repository den vollständigen Ordner
   `custom_components/manual_energy_metering` nach
   `<Konfigurationsverzeichnis>/custom_components/manual_energy_metering`.
   Bei Home Assistant OS beginnt dieser Pfad normalerweise mit `/config`. Falls
   `custom_components` noch nicht existiert, lege den Ordner an.
4. Prüfe, dass die Datei anschließend unter
   `<Konfigurationsverzeichnis>/custom_components/manual_energy_metering/manifest.json`
   liegt. Eine zusätzliche Verzeichnisebene aus dem Namen des ZIP-Archivs ist an
   dieser Stelle falsch.
5. Starte Home Assistant vollständig neu.

<!-- ha-marketplace:exclude-end -->

## Zähler einrichten

Schließe nach der Installation die Einrichtung ab, falls sie automatisch
angezeigt wird. Du kannst sie auch unter **Einstellungen > Geräte & Dienste >
Integration hinzufügen > Manuelle Energiemessung** öffnen. Lege für jeden
physischen Zähler einen eigenen Integrationseintrag an.

Anschließend erscheint **Manuelle Energiemessung** im Reiter **Integrationen** als
eigene Kachel. Nach einem Klick auf die Kachel erscheint für jeden angelegten
Zähler ein separater Konfigurationseintrag.

## Aktualisierung

### Aktualisierung über den Marketplace (Home Assistant ab 2026.11)

1. Öffne **Einstellungen > Marketplace** und bestätige gegebenenfalls den Hinweis
   zu Community-Inhalten.
2. Öffne **Einstellungen > Updates**, wähle **Manual Energy Metering** und
   installiere die angebotene Release-Version.
3. Starte Home Assistant vollständig neu, um das Update anzuwenden. Die Erinnerung
   an den Neustart erscheint unter **Einstellungen > System > Reparaturen**.

### Manuelle Aktualisierung

1. Lade das Archiv des gewünschten, vorzugsweise neuesten GitHub-Releases herunter
   und entpacke es.
2. Ersetze den vorhandenen Ordner
   `<Konfigurationsverzeichnis>/custom_components/manual_energy_metering` vollständig
   durch den gleichnamigen Ordner aus dem neuen Release. Kopiere nicht das gesamte
   Repository in `custom_components`.
3. Starte Home Assistant vollständig neu. Ein bloßes Neuladen der Integration
   reicht nach einer Code-Aktualisierung nicht aus.

Die vorhandenen Integrationseinträge müssen für ein Update nicht gelöscht oder
neu angelegt werden. Zählerstände und Konfigurationen liegen außerhalb des
Integrationsordners im Home-Assistant-Speicher und bleiben beim Ersetzen des
Integrationsordners erhalten. Erstelle unabhängig davon vor Home-Assistant-Updates
regelmäßig ein Backup deiner Installation.

## Zählerstände verwalten

Öffne **Einstellungen > Geräte & Dienste**, wähle **Manuelle Energiemessung**
im Reiter **Integrationen** und klicke beim gewünschten Zähler auf das
Zahnradsymbol.

Auf der Verwaltungsseite kannst du Zählerstände eintragen, bearbeiten, löschen
und die vollständige Historie ansehen. Es können auch Zählerstände hinzugefügt
werden, die zwischen zwei vorhandenen Messwerten liegen. Die Interpolationen
werden anschließend entsprechend angepasst.

Beim Anlegen wählst du die Einheit, in der der reale Zähler zählt. In dieser
Einheit werden alle Zählerstände der primären Entität erfasst. Unter
**Sekundäre Entitäten** kannst du weitere Einheiten desselben Zählertyps
anwählen oder abwählen. Jede ausgewählte Einheit erhält einen eigenen Sensor
und eine Spalte mit den umgerechneten Zählerständen.

Um einen Zähler zu finalisieren, öffne beim Zähler **Neu konfigurieren**,
aktiviere **Zähler finalisieren** und speichere die Einstellung. Die
Verwaltungsseite und die Dashboard-Karte blenden die Eingabeformulare aus.
Die Finalisierung sperrt das Hinzufügen, Bearbeiten und Löschen von
Zählerständen auch für Automatisierungen. Du kannst weiterhin die Historie
einsehen, CSV-Dateien exportieren und sekundäre Entitäten abwählen.
Schalte **Zähler finalisieren** wieder aus und speichere, um Zählerstände
zu ändern oder neue sekundäre Entitäten hinzuzufügen.

Über **CSV exportieren** kannst du dort alle erfassten Zählerstände
herunterladen. Wähle beim Hinzufügen eines weiteren Zählers **Exportierte
CSV-Datei importieren**. Du kannst den vorgeschlagenen Zählernamen beim Import
ändern.

Du kannst außerdem die Stundenhistorie eines kompatiblen physischen Zählers von
einer Home-Assistant-Instanz auf eine andere übertragen:

1. Öffne in der Quellinstanz **Einstellungen > Geräte & Dienste > Integration
   hinzufügen > Manuelle Energiemessung**.
2. Wähle **Energy-Dashboard-Zähler exportieren**, anschließend den Zähler und
   Zählertyp sowie eine der verfügbaren CSV-Einheiten und lade die Datei
   herunter.
3. Füge in der Zielinstanz erneut **Manuelle Energiemessung** hinzu und wähle
   **Exportierte CSV-Datei importieren**.

Beim CSV-Export und -Import kannst du jede unterstützte Einheit des Zählertyps
auswählen. Die primäre Einheit wird beim Anlegen festgelegt. Wenn du die CSV
in einer anderen Einheit importierst, erhältst du einen weiteren, unabhängigen
Zähler mit dieser primären Einheit. Beim Export der Historie eines physischen
Gaszählers sind `kWh` für Energie und `m³` für Volumen voreingestellt. Für
Wasserhistorien ist `L` voreingestellt. Vorhandene Lücken in der Stundenhistorie
bleiben nach dem Import erhalten.
Negative Stundenverbräuche aus fehlerhaften Quelldaten werden als `0`
exportiert. Ihr ursprünglicher Wert bleibt in der CSV-Spalte `original_change`
erhalten und wird außerdem auf der Exportseite aufgeführt.

Zusätzlich stehen unter **Entwicklerwerkzeuge > Aktionen** die Aktionen
`manual_energy_metering.add_reading` und
`manual_energy_metering.delete_reading` für Automatisierungen zur Verfügung.
Zum Löschen ist der exakte gespeicherte Zeitstempel erforderlich.

### Tankvorgänge erfassen

Wähle beim Anlegen **Fahrzeug (Tankvorgänge)** und gib dem Auto einen Namen.
Im nächsten Schritt kannst du deine bisherigen Tankvorgänge als CSV-Datei
hochladen. Lass das Feld leer, wenn du mit einem leeren Fahrzeug starten möchtest.

Über das Zahnradsymbol des Fahrzeugs kannst du Tankvorgänge eintragen,
bearbeiten und löschen. Für die Eingabe auf dem Dashboard wählst du in der
Karte **Manuelle Energiemessung** den Kilometerstand des Fahrzeugs aus.

Öffne beim Fahrzeug **Neu konfigurieren**, aktiviere **Fahrzeug finalisieren**
und speichere. Die Fahrzeugübersicht und die Dashboard-Karte blenden die
Eingabe aus. Die Sperre gilt für das Hinzufügen, Bearbeiten und Löschen von
Tankvorgängen, auch über Automatisierungen und den CSV-Import. Du kannst
weiterhin den Verlauf ansehen und die Tankvorgänge als CSV exportieren.
Solange das Fahrzeug in Home Assistant aktiviert ist, fließen seine Daten
in die Vergleiche und gemeinsamen Statistiken ein. Schalte **Fahrzeug
finalisieren** wieder aus und speichere, um die Bearbeitung freizugeben.

Gib Datum und Uhrzeit, die Tageskilometer und die getankte Menge in Litern ein.
Wenn der vorherige Eintrag einen Kilometerstand enthält, genügt der aktuelle
Kilometerstand für die Berechnung der Strecke. Manuell eingetragene Tageskilometer
haben Vorrang. Bei Änderungen berechnet die Integration die automatischen
Strecken neu. Für Verbrauch und Kosten pro 100 km muss die Gesamtstrecke
des Tankintervalls positiv sein.

Im Feld **Tage seit dem letzten Tankvorgang** kannst du eine Dezimalzahl
wie **1,5** eingeben. Lässt du das Feld leer, berechnet die Integration den
Abstand aus Datum und Uhrzeit der beiden Tankvorgänge. 36 Stunden entsprechen
1,5 Tagen. Beim ersten Tankvorgang bleibt der Wert ohne manuelle Angabe leer.
Ein Anfangskilometerstand zählt dabei nur für die Strecke.

Beim Bearbeiten erkennst du automatisch berechnete Abstände am leeren Feld.
Wenn du einen Tankvorgang einfügst, verschiebst oder löschst, berechnet die
Integration die betroffenen Abstände neu. Manuelle Angaben bleiben erhalten.
Zum Wechsel auf die automatische Berechnung leerst du das Feld und speicherst.

Das Häkchen **Vollgetankt** ist bei neuen Tankvorgängen gesetzt. Entferne es
bei einer Teilbetankung. Verbrauch und Kosten pro 100 km bleiben offen,
bis du wieder volltankst. Dann addiert die Integration die Liter, Beträge
und Tageskilometer der aufeinanderfolgenden Teilbetankungen und der
abschließenden Vollbetankung. Sie trägt beide Werte bei allen beteiligten
Tankvorgängen ein. Bei 10 L für 15 € auf 100 km und anschließend 20 L für
30 € auf 400 km ergibt das **6 L/100 km** und **9 €/100 km** für beide Einträge.
Die Liste zeigt den Füllstand in der Spalte **Voll**. Beim Bearbeiten kannst du
das Häkchen korrigieren.

Kilometerstand, Kraftstoffart und Rechnungsbetrag in Euro und Cent sind optional.
Fehlt ein Betrag, bleiben bei diesem Tankvorgang Literpreis, Gesamtkosten
und die beiden Kostendurchschnitte leer. Die Kosten pro 100 km bleiben für
das gesamte Tankintervall offen, bis alle Beträge vorliegen.

Bei 500 km Strecke, 40 L und 68,40 € ergeben sich **8 L/100 km**
(`40 ÷ 500 × 100`), **1,71 €/L** (`68,40 ÷ 40`) und **13,68 €/100 km**
(`68,40 ÷ 500 × 100`). Die Tabelle zeigt diese Werte für jeden Tankvorgang.

Jedes Fahrzeug erhält 16 Sensoren. Sie zeigen Kilometerstand, Strecke,
Tage seit dem letzten Tankvorgang, getankte Menge, Rechnungsbetrag,
Kraftstoffart, Verbrauch, Literpreis und Kosten pro 100 km für jeden Tankvorgang
sowie die **getankte Gesamtmenge**, die **Kraftstoffkosten gesamt**, die
**gefahrenen Kilometer gesamt**, den **Durchschnittsverbrauch**, den
**durchschnittlichen Preis pro Liter**, die **durchschnittlichen Kosten
pro 100 km** und die **durchschnittlichen Tage zwischen Tankvorgängen**.

Nach dem Update und dem Neustart von Home Assistant legt die Integration
die zusätzlichen Sensoren auch für bereits eingerichtete Fahrzeuge automatisch
an. Sie trägt fehlende Tagesabstände einmalig nach, auch bei finalisierten
Fahrzeugen, und berechnet den gesamten Verlauf.

Für den Tagesdurchschnitt addiert die Integration bei jedem Tankvorgang
alle bisher bekannten Abstände und teilt die Summe durch deren Anzahl.
Teilbetankungen zählen mit. Bei 1,5 und 3 Tagen beträgt der Durchschnitt
2,25 Tage.

Die Gesamtstrecke summiert die eingegebenen und berechneten Tageskilometer
seit dem ersten Tankvorgang. Alle Tankvorgänge zählen zur Gesamtmenge.
Die Gesamtkosten summieren die bekannten Beträge. Für den Durchschnittsverbrauch
zählen nur abgeschlossene Tankintervalle mit bekannter, positiver Gesamtstrecke.
Die Integration teilt deren gesamte Literzahl durch die Summe ihrer Strecken
und multipliziert das Ergebnis mit 100. Bis zum nächsten Volltanken bleibt
der bisherige Durchschnitt erhalten.

Für den durchschnittlichen Literpreis teilt die Integration die Gesamtkosten
durch die Literzahl der Tankvorgänge mit bekanntem Betrag. Für die Durchschnittskosten
pro 100 km zählen nur abgeschlossene Tankintervalle mit vollständigen Beträgen
und positiver Gesamtstrecke. Die Integration teilt deren Kosten durch die Summe
ihrer Strecken und multipliziert das Ergebnis mit 100.

Die Integration berechnet die Summen und die Durchschnittswerte für jeden
Tankzeitpunkt neu und interpoliert die Zahlenwerte dazwischen linear.
Der Verlauf zeigt den Kilometerstand und die Summen am Stundenende sowie
die zeitgewichteten Stundenmittel der übrigen Zahlenwerte. Die Kraftstoffart
wechselt zum Tankzeitpunkt. Für diesen Textsensor gilt die Aufbewahrungsdauer
des Home-Assistant-Recorders. Die Verwaltungstabelle zeigt alle Tankvorgänge
mit ihren genauen Zeitpunkten und den berechneten Werten.

Ab zwei aktiven Fahrzeugen zeigt die Fahrzeugübersicht die verfügbaren
Verlaufslinks unter **Fahrzeuge vergleichen** und **Alle Fahrzeuge zusammen**.
Unter **Fahrzeuge vergleichen** kannst du alle 16 Sensoren vergleichen.
Ein einzelner Messwert erscheint als Link, sobald mindestens zwei aktive
Fahrzeuge dafür Messwerte und jeweils einen aktivierten Sensor haben.
Mit **Alle Durchschnittswerte** öffnest du die verfügbaren Durchschnitte
für Verbrauch, Literpreis, Kosten pro 100 km und Tage zwischen Tankvorgängen
gemeinsam im Home-Assistant-Verlauf.

Beim ersten aktiven Fahrzeug legt die Integration einmalig acht gemeinsame
Sensoren an. Suche unter **Einstellungen → Geräte & Dienste → Entitäten** nach
**Alle Fahrzeuge**. Die Sensoren liefern Gesamtmenge (L), Gesamtkosten (€),
Gesamtstrecke (km), Durchschnittsverbrauch (L/100 km), Durchschnittspreis
(€/L), Durchschnittskosten (€/100 km), Tage seit dem letzten Tankvorgang
und durchschnittliche Tage zwischen Tankvorgängen. In der Fahrzeugübersicht öffnet
**Alle Fahrzeuge zusammen** die Verlaufslinks zu diesen Sensoren.

Bei jedem Tankvorgang zeigt die Flotte den Abstand zum vorherigen Tanken
desselben Fahrzeugs. Für den gemeinsamen Tagesdurchschnitt zählt jeder
bekannte Abstand aller aktiven Fahrzeuge einmal, auch bei zeitgleichen
Tankvorgängen.

Die Sensoren aktualisieren sich automatisch, sobald du Tankvorgänge änderst
oder Fahrzeuge aktivierst oder deaktivierst. Für die Durchschnittswerte
addiert die Integration die Mengen, Strecken und Kosten der berücksichtigten
Tankvorgänge. Eine Teilbetankung zählt sofort zu den Summen. Erst wenn
**dasselbe Fahrzeug** wieder volltankt, zählt der Tankabschnitt für den
Durchschnittsverbrauch und bei vollständigen Beträgen für die Durchschnittskosten
pro 100 km. Für den Durchschnittspreis pro Liter zählen alle Tankvorgänge
mit bekanntem Betrag.

Für Automatisierungen nutze `manual_energy_metering.add_refueling` mit
`config_entry_id`, `timestamp`, `liters` und `trip_distance`. Mit einem vorherigen
Kilometerstand kannst du `odometer` anstelle von `trip_distance` angeben.
`days_since_last_refueling`, `amount` und `fuel_type` sind optional.
Setze `full_tank` bei einer Teilbetankung
auf `false`. Der Standardwert ist `true`. Ein erneuter Eintrag zum gleichen Zeitpunkt
ersetzt den bisherigen Tankvorgang. Mit `manual_energy_metering.delete_reading`
kannst du ihn anhand des gespeicherten Zeitpunkts löschen.

### Tankvorgänge als CSV exportieren und importieren

Wähle in der Fahrzeugübersicht **CSV exportieren**, um alle Tankvorgänge
herunterzuladen. Die Datei enthält alle 22 Spalten des Fahrzeugformats.
Ungenutzte Spalten wie `Reifen`, `Tankstelle` und `Verbrauch` bleiben leer.
Die Integration berechnet den Verbrauch beim Import neu.

Der Export schreibt das lokale Datum in `Datum` und die Uhrzeit in `Bemerkung`.
Die Felder `Währung` und `Bemerkung` stehen in Anführungszeichen. Der Import
erkennt `18:47 Uhr` und `18:47` auch in Freitext wie `Auf der Rückfahrt um 18:47 Uhr getankt`.
Bei mehreren unterschiedlichen Uhrzeiten in einer Bemerkung meldet der Import
die betroffene Zeile. Bei einem neuen Eintrag setzt die Integration
die Sekunden auf null. Bei mehreren Einträgen in derselben Minute vergibt
sie unterschiedliche Sekunden. Bereits gespeicherte Uhrzeiten bleiben erhalten.

Stimmt der Tagesabstand mit der Zeit zwischen zwei aufeinanderfolgenden
Tankvorgängen überein, steht in `Bemerkung` nur die Uhrzeit. Bei einer
Abweichung schreibt der Export zum Beispiel
`18:47 Uhr; 2,50 Tage seit dem letzten Tankvorgang`. Eine manuelle Angabe
beim ersten Tankvorgang wird ebenfalls exportiert.

Der Import übernimmt die Tagesangabe auch aus Freitext, zum Beispiel
`Tage seit dem letzten Tankvorgang: 2.5`. Fehlt sie, berechnet die Integration
den Abstand aus den Zeitstempeln. Bei einer erneuten Einfuhr kann die Angabe
einen automatisch berechneten Abstand ersetzen. Manuell gespeicherte Werte
bleiben erhalten. Bei widersprüchlichen Tagesangaben meldet der Import die
betroffene Zeile.

Wähle beim Anlegen des Fahrzeugs **Tankvorgänge importieren**. Für ein bestehendes
Fahrzeug öffne unter **Einstellungen → Geräte & Dienste** die Integration und
wähle beim Fahrzeug **Neu konfigurieren**. Lade eine UTF-8-Datei mit Semikolon
als Trennzeichen hoch. Der Import akzeptiert
Dezimalkomma und Dezimalpunkt. Die Kosten müssen in EUR angegeben sein.
Die Datei kann auch zusätzliche Spalten enthalten. Zwischen dem ersten und
dem letzten Eintrag des Fahrzeugs dürfen höchstens 100 Jahre liegen.
Der Import berücksichtigt dabei auch die bereits gespeicherten Einträge.

```csv
Datum;Km-Stand;Teil-Km;Spritmenge;Kosten;Währung;Tankart;Kraftstoff;Bemerkung
23.02.2010;1500;500;40,00;68,40;"EUR";1;7;"18:47 Uhr"
03.02.2010;1000;;;;"";3;7;"08:15 Uhr"
```

Die CSV benötigt `Datum` im Format `TT.MM.JJJJ`, `Spritmenge` und mindestens
eine der Spalten `Km-Stand` oder `Teil-Km`. `Kosten`, `Währung`, `Tankart`
und `Kraftstoff` sind optional.
Alternativ kannst du die Spalten `Tachostand`, `Distanz` und `Gesamtkosten`
verwenden. Bei fehlenden Tageskilometern berechnet die Integration die Strecke
aus den Kilometerständen. Verbrauch und Literpreis berechnet sie aus den Belegen.

Die Spalte `Tankart` kennzeichnet Vollbetankungen mit `1` und Teilbetankungen
mit `2`. Fehlt die Angabe, gilt der Tankvorgang als Vollbetankung. Eine
Erstbetankung (`3`) ohne Menge und Kosten dient als Anfangskilometerstand.
Ungültige Einträge (`0`) überspringt der Import. Die Kraftstoffnummern
`7` und `20` stehen beispielsweise für Super und E10. Für eigene
Kraftstoffarten enthält die Spalte `Kraftstoff` den eingegebenen Namen.

Der Import gleicht jede Zeile mit einem bereits gespeicherten Tankvorgang ab.
Er vergleicht das lokale Datum, die Literzahl und den Kilometerstand. Fehlt
ein Kilometerstand, vergleicht er die Tageskilometer. Bei einer mehrdeutigen
Zuordnung kannst du die Kilometerangaben korrigieren und die Datei erneut hochladen.
Bei einem Treffer bleiben Uhrzeit und vorhandene Angaben erhalten. Der Import
ergänzt fehlende Werte wie den Rechnungsbetrag oder die Tankart und berechnet
die Sensorwerte neu. Ein erneuter Import kann die Tankart auch für ältere
Einträge nachtragen, bei denen sie noch nicht gespeichert wurde.
Das Ergebnis zeigt, wie viele Einträge hinzugefügt, ergänzt oder unverändert
übernommen wurden.

Der Import verwendet die Home-Assistant-Zeitzone. Fehlt in der Bemerkung
eine Uhrzeit, vergibt er Uhrzeiten ab 12:00 Uhr im Minutenabstand und
berücksichtigt die Reihenfolge der Kilometerstände. Bei einem Fehler kannst
du die Datei korrigieren und erneut hochladen.

### Gasvolumen und Energie umrechnen

Multipliziere die Differenz zweier Gaszählerstände mit dem Brennwert und der
Zustandszahl, um die verbrauchte Energie zu berechnen.

**Energie (kWh) = Gasverbrauch (m³) × Brennwert (kWh/m³) × Zustandszahl**

Der Brennwert hängt von der Gaszusammensetzung ab und kann sich mit der Zeit
ändern. Die Zustandszahl rechnet das gemessene Volumen anhand von Druck und
Temperatur auf den Normzustand um.
Verwende die Werte aus der Gasrechnung für den jeweiligen Zeitraum.

Du kannst beide Werte beim Anlegen eines Gaszählers oder später unter
**Neu konfigurieren** frei eingeben. Die bearbeitbaren Standardwerte von
`11,0 kWh/m³` und `0,95` ergeben einen Schätzwert von `10,45 kWh` pro
gemessenem Kubikmeter. Mit diesen Werten ergeben `100 m³` beispielsweise
`1.045 kWh`.

Wenn du beim CSV-Export eines manuellen Zählers zwischen Gasvolumen und Energie
umrechnest, gelten die Einstellungen des Zählers. Beim CSV-Import und beim
Export externer Statistiken kannst du die Faktoren direkt eingeben. Pro CSV
gilt ein Wertepaar für die gesamte Historie. Die Integration speichert die
Zählerstände in der gewählten Zählereinheit.

## Energy Dashboard

Wähle die Zählerentität von der Geräteseite, zum Beispiel `sensor.wasserzaehler`,
im **Verlauf** und unter **Einstellungen > Dashboards > Energie** aus. Auf der
Verwaltungsseite öffnet **Verbrauchsverlauf öffnen** den vollständigen Zeitraum
der Ablesungen. Der Verlauf zeigt den berechneten Zählerstand am Stundenende.
Das Energy Dashboard verwendet den Stundenverbrauch aus denselben Ablesungen.

Nach einem Update wechselt das Energy Dashboard automatisch von der bisherigen
`manual_energy_metering:`-Statistik zur passenden Zählerentität, sobald deren
Statistik verfügbar ist. Die bisherigen IDs werden für vorhandene Verweise wie
Statistikkarten weiter aktualisiert. Das Dashboard übernimmt Änderungen der
Entitäts-ID. Wird die Entität deaktiviert oder vom Recorder ausgeschlossen,
wechselt das Dashboard zur bisherigen Statistik zurück. Sobald die Historie
der Entität wieder verfügbar ist, verwendet das Dashboard wieder die Entität.

Jede sekundäre Entität hat eine eigene, kopierbare Statistik-ID. Die Umrechnung
zwischen Gasvolumen und Energie verwendet den Brennwert und die Zustandszahl
des Zählers. Änderst du einen der beiden Werte, wird die betroffene Historie
neu berechnet.
Beim Abwählen einer Einheit werden ihr Sensor und die abgeleitete
Stundenstatistik entfernt. Beim erneuten Aktivieren baut die Integration
die Statistik aus den gespeicherten Zählerständen auf.
Kann eine aktivierte Sekundäreinheit einen Stundenwert nicht darstellen,
bleibt der betroffene Wert in ihrer Statistik leer. Primäre Ablesungen und
Statistiken werden weiterhin in der ursprünglichen Zählereinheit aktualisiert.

Zwischen zwei Ablesungen wird die Differenz proportional zur tatsächlich
verstrichenen Zeit auf Stundenintervalle verteilt. Angefangene Stunden
erhalten den entsprechenden Teilverbrauch. Vor der ersten und nach der letzten
Ablesung wird kein Verbrauch extrapoliert.

### Beispiel für einen Gaszähler mit Ablesung in m³ und Verbrauch in kWh

1. Lege den Gaszähler mit `m³` als primärer Einheit an und trage die
   Zählerstände so ein, wie du sie am Gerät abliest, etwa `1200 m³` und bei
   der nächsten Ablesung `1205 m³`.
2. Aktiviere auf der Verwaltungsseite unter **Sekundäre Entitäten** die
   Einheit `kWh`. Die Tabelle zeigt die umgerechneten Werte neben den
   eingetragenen Zählerständen. Kopiere die Statistik-ID für `kWh`.
3. Wähle diese Statistik unter **Einstellungen > Dashboards > Energie** beim
   Gasverbrauch aus. Die Differenz von `5 m³` ergibt mit Brennwert und
   Zustandszahl aus den obigen Standardeinstellungen einen Energieverbrauch von
   `52,25 kWh`. Weitere Zählerstände trägst du wie gewohnt in `m³` ein.

## Dashboard-Karte

Mit der Dashboard-Karte **Manuelle Energiemessung** kannst du einen Zählerstand
direkt im Dashboard eintragen. Füge sie über **Dashboard bearbeiten > Karte
hinzufügen > Manuelle Energiemessung** hinzu und wähle die primäre Zählerentität.

Im Karteneditor können die Foto-Schaltflächen unabhängig vom übrigen
Karteninhalt und unabhängig von einer Provider-Konfiguration ein- oder
ausgeblendet werden.

### Fotoerkennung

Die Fotoerkennung wird für jeden Zähler separat konfiguriert. Richte sie beim
Anlegen des Zählers oder später unter **Einstellungen > Geräte & Dienste >
Manuelle Energiemessung > Neu konfigurieren** ein.

Trage die Adresse eines OpenAI-kompatiblen Vision-Providers ein, zum Beispiel
`http://192.168.1.10:11434` für Ollama, sowie ein API-Token, falls der Provider
eines benötigt. Modell und Prompt sind vorausgefüllt und können für jeden Zähler
angepasst werden. Auch die Bildkomprimierung lässt sich pro Zähler ein- oder
ausschalten.

Wähle für **Foto hochladen** in der Dashboard-Karte zwischen **Nur Datum** und
**Datum und Zählerstand**. Der Browser merkt sich die Auswahl je Zähler auch
beim Neuladen der Seite. Bei **Nur Datum** liest der Browser den
Aufnahmezeitpunkt aus den Fotometadaten. Fehlt diese Angabe, bleibt der bisherige
Ablesezeitpunkt im Formular stehen. Trage den Zählerstand manuell ein. Ohne
konfigurierten Provider ist der Schalter ausgegraut und der Upload verwendet
**Nur Datum**.

**Datum und Zählerstand** und **Foto aufnehmen** senden das Bild zur Erkennung
an den konfigurierten Provider. Die Integration speichert es nicht dauerhaft.
Für den Provider können eigene Speicher- und Datenschutzregeln gelten. Der
Fortschrittsbalken zeigt den aktuellen Schritt und markiert bei einem Fehler
den zuletzt erreichten Schritt. Bei einem Upload verwendet das Formular den
Aufnahmezeitpunkt, falls er verfügbar ist. Sonst verwendet es die aktuelle Zeit.

Prüfe den Zählerstand und das Ablesedatum und wähle **Zählerstand eintragen**,
um den Datensatz zu speichern.

Die Integration enthält die Karte und registriert sie automatisch. Lade den
Browser neu, falls die Karte nach der Einrichtung in der Kartenauswahl fehlt.
Starte nach einem Integrationsupdate zuerst Home Assistant vollständig neu.

## Zeitangaben und Entitätsverlauf

`recent_readings` und `last_reading_timestamp` sind Attribute der jeweiligen
Sensorentität und keine eigenen Menüpunkte. Du findest sie so:

1. Öffne **Entwicklerwerkzeuge > Zustände**.
2. Suche die Sensorentität des Zählers, zum Beispiel `sensor.wasserzaehler`.
3. Öffne beziehungsweise erweitere die Entität und lies ihre Zustandsattribute.

`recent_readings` enthält dort die letzten 50 Ablesungen mit Wert und gespeichertem
Ablesezeitpunkt. `last_reading_timestamp` enthält den Zeitpunkt der neuesten
Ablesung.

Alle Ablesungen speichert Home Assistant intern in einer Datei unter
`<Konfigurationsverzeichnis>/.storage/manual_energy_metering.<interne_zaehler_id>`.
Das Verzeichnis `.storage` ist versteckt und gehört zur internen Datenhaltung von
Home Assistant. Für die normale Nutzung muss und sollte diese Datei nicht manuell
geöffnet oder bearbeitet werden.

Der Zähler berechnet die Stundenwerte für den Verlauf und das Energy Dashboard
aus den gespeicherten Ablesezeitpunkten. Die Integration ersetzt für diese
Entitäten die automatisch aufgezeichnete Zustandshistorie durch die berechnete
Stundenkurve.

## Beispiele

Bei einem Wasserzähler mit `1 L` am 1. Januar um 00:00 Uhr und
`25 L` am 2. Januar um 00:00 Uhr entstehen 24 Stundenwerte zu jeweils `1 L`.

Bei einem Stromzähler mit `1000 kWh` am 1. Januar um 00:00 Uhr und `9760 kWh`
am 1. Januar des Folgejahres ergibt sich ein täglicher Verbrauch von
`24 kWh = (9760 kWh - 1000 kWh) / 365 Tage` beziehungsweise ein stündlicher
Verbrauch von `1 kWh`.

## Lizenz

Dieses Projekt wird unter der [MIT-Lizenz](LICENSE) veröffentlicht. Sie erlaubt
insbesondere die private und kommerzielle Nutzung, Änderung, Weiterentwicklung und
Weitergabe. Bei Kopien oder wesentlichen Teilen der Software müssen der
Copyright-Hinweis und der Lizenztext erhalten bleiben.

Teile dieses Projekts wurden mit Unterstützung generativer KI, darunter OpenAI
Codex, erstellt und anschließend menschlich geprüft und weiterbearbeitet. Daraus
entstehen keine zusätzlichen Einschränkungen gegenüber der MIT-Lizenz.
