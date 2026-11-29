# Vogeltränke

Steuerung für die Heizung einer Vogeltränke. Eine Tapo-P110-Steckdose schaltet die
Heizung nach der Außentemperatur. Eine kleine Web-App zeigt den Stand und den
Stromverbrauch und erlaubt das Schalten von Hand.

## Aufbau

| Teil | Datei | Aufgabe |
|---|---|---|
| Watchdog | `watchdog/traenke_watchdog.py` | läuft per Cron alle 5 Minuten, entscheidet und schaltet die Dose |
| App | `index.html`, `api.php` | Status, Bedienung, Verbrauch, Einstellungen |
| Datenbank | `sql/schema.sql` | Tabellen `traenke_*` |
| Konfiguration | `config.example.json` | Vorlage für `/etc/traenke/config.json` |

Die App spricht nie mit der Steckdose. Sie schreibt Betrieb und Einstellungen in die
Datenbank; der Watchdog führt sie beim nächsten Lauf aus und schreibt den Stand
zurück. Die Datenbank ist damit die einzige Quelle für beide Seiten.

Die Tabellen liegen in der Datenbank einer Wetter-Pipeline neben deren Tabelle
`weather_readings` (Spalten `timestamp`, `temp_c`). Aus ihr liest der Watchdog die
Außentemperatur.

## Regeln

- **Automatik:** Mittel der Außentemperatur über die letzte Stunde. Unter der
  Einschalttemperatur (Vorgabe 1 °C) geht die Heizung an, über der
  Ausschalttemperatur (Vorgabe 3 °C) aus, dazwischen bleibt sie, wie sie ist.
  Der Abstand beträgt mindestens 1 K.
- **Keine Temperatur:** Der Zustand bleibt. Fehlende Messwerte schalten die
  Heizung nie ab.
- **Handbetrieb An/Aus:** gilt bis zum täglichen Reset (Vorgabe 22:00) oder bis zum
  wöchentlichen Reset (Vorgabe Sonntag zur selben Uhrzeit), danach wieder Automatik.
- **Schalten an der App vorbei** (Tapo-App, Taste an der Dose): gilt als Handbetrieb
  bis zum nächsten täglichen Reset.
- **Meldungen:** Fehlt die Temperatur länger als `nodata_notify_min` Minuten (Vorgabe 30)
  oder ist die Dose in `plug_fail_notify_runs` Läufen nacheinander nicht erreichbar
  (Vorgabe 2), ruft der Watchdog ein Meldeprogramm auf (`notify_cmd`, Aufruf
  `<cmd> BLOCKED|INFO "<text>"`), einmal beim Eintritt und einmal bei der Behebung.
  Beide Schwellen stehen in der Konfiguration; fehlen sie, gelten die Vorgaben.

## Verbrauch

Die P110 misst Leistung und Tagesverbrauch selbst. Der Watchdog schreibt je Tag eine
Zeile nach `traenke_verbrauch_tag`. Daraus rechnet die App:

- Heute, Woche (ab Montag), Monat
- Heizperiode: Heizjahr vom 1.7. bis 30.6., angezeigt vom ersten bis zum letzten Tag
  mit Verbrauch
- Stromzähler: Summe über alles in Wh mit zwei Nachkommastellen
- Kosten: Verbrauch des laufenden Monats mal `strompreis_ct_kwh` aus der Konfiguration,
  in Euro mit fünf Nachkommastellen; fehlt der Preis, entfällt die Anzeige

Bei beiden Zählern dreht die letzte Rolle stetig wie bei einem mechanischen Zählwerk.

Zwischen zwei Läufen des Watchdogs zählen beide Zähler im Browser mit der zuletzt
gemessenen Leistung weiter (höchstens 6 Minuten) und laufen nie rückwärts.

## Installation

Voraussetzungen: Python ≥ 3.11 mit `tapo` und `psycopg2`, PHP 8 mit `pdo_pgsql`,
PostgreSQL, Apache.

1. Tabellen anlegen: die Statements aus `sql/schema.sql` einzeln in `psql` ausführen.
2. Konfiguration: `config.example.json` nach `/etc/traenke/config.json` kopieren und
   ausfüllen. Lesbar für den Benutzer des Watchdogs und für den Webserver, für alle
   anderen nicht (`640`, Gruppe des Webservers).
3. Cron für den Benutzer des Watchdogs:

   ```
   */5 * * * * /usr/bin/flock -n <logverzeichnis>/watchdog.lock /usr/bin/python3 <pfad>/watchdog/traenke_watchdog.py
   ```

4. App: Verzeichnis im DocumentRoot ausliefern. Sie ist für das Heimnetz gedacht und
   hat keine Anmeldung.

## Lizenz

© Dr. Ralf Korell
