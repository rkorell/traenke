#!/usr/bin/env python3
# traenke_watchdog.py — Temperatur-Watchdog für die Vogeltränkenheizung (Tapo P110)
# Modified: [2026-11-28 12:30] - Erstfassung: Weather-API, 60-min-Mittel, Hysterese, Halten bei Datenausfall, fleet-notify
# Modified: [2026-11-28 15:20] - Umbau auf DB: Mittel aus weather_readings, Modus/Einstellung/Status/Ereignis/Verbrauch in traenke_*-Tabellen, Konfiguration aus /etc/traenke/config.json
# Modified: [2026-11-28 16:20] - Meldeschwellen nodata_notify_min und plug_fail_notify_runs aus config.json, Vorgaben 30 min / 2 Läufe
#
# Aufruf (Cron, alle 5 min):  python3 traenke_watchdog.py
#
# Ablauf je Lauf:
#   1. Mittel der Außentemperatur über WINDOW_MIN aus weather_readings; gültig nur mit einem Wert jünger als MAX_DATA_AGE_S
#   2. Automatik mit Hysterese: Mittel < t_ein -> AN, Mittel > t_aus -> AUS, dazwischen bleibt das Soll;
#      ohne gültige Temperatur bleibt das Soll unverändert (nie Abschalten wegen Datenausfall)
#   3. Handbetrieb (an/aus) endet mit gueltig_bis, danach wieder Automatik
#   4. Wurde die Dose an der App vorbei geschaltet, gilt das als Handbetrieb bis zum nächsten täglichen Reset
#   5. Dose nur schalten, wenn Ist != Soll; Leistung und Tagesverbrauch in die DB
# Meldungen über fleet-notify nur bei Eintritt (BLOCKED) und Behebung (INFO) eines Fehlers.

import asyncio
import json
import logging
import subprocess
import sys
from datetime import datetime, timedelta

import psycopg2
from tapo import ApiClient

CONFIG_FILE = "/etc/traenke/config.json"

WINDOW_MIN = 60             # Mittelungsfenster
MAX_DATA_AGE_S = 600        # jüngster gültiger Wert darf höchstens so alt sein
# Meldeschwellen: Vorgaben, überschreibbar in config.json (nodata_notify_min, plug_fail_notify_runs)
NODATA_NOTIFY_MIN = 30      # Meldung, wenn so lange keine gültige Temperatur kam
PLUG_FAIL_NOTIFY_RUNS = 2   # Meldung nach so vielen Fehlläufen der Dose in Folge
PLUG_TIMEOUT_S = 20

log = logging.getLogger("traenke")


def load_config() -> dict:
    with open(CONFIG_FILE) as f:
        return json.load(f)


def notify(cfg: dict, level: str, message: str) -> None:
    if not cfg.get("notify_cmd"):
        return
    try:
        subprocess.run([cfg["notify_cmd"], level, message], timeout=15, capture_output=True,
                       env={"PATH": "/usr/local/bin:/usr/bin:/bin", "FLEET_CTX": "Tränke"})
    except Exception as e:
        log.warning(f"fleet-notify fehlgeschlagen: {e}")


def fmt_min(delta: timedelta) -> str:
    return f"{int(delta.total_seconds() // 60)} min"


def onoff(value) -> str:
    return {True: "AN", False: "AUS", None: "unverändert"}[value]


def next_daily_reset(now: datetime, reset_zeit) -> datetime:
    t = now.replace(hour=reset_zeit.hour, minute=reset_zeit.minute, second=0, microsecond=0)
    return t if t > now else t + timedelta(days=1)


def read_temperature(cur) -> tuple:
    """Liefert (mittel_c, None) oder (None, Grund)."""
    cur.execute("""
        SELECT avg(temp_c), count(*), max(timestamp) > now() - make_interval(secs => %s)
          FROM weather_readings
         WHERE timestamp > now() - make_interval(mins => %s) AND temp_c IS NOT NULL
    """, (MAX_DATA_AGE_S, WINDOW_MIN))
    mean, n, fresh = cur.fetchone()
    if not n:
        return None, f"kein Messwert in den letzten {WINDOW_MIN} min"
    if not fresh:
        return None, f"jüngster Messwert älter als {MAX_DATA_AGE_S // 60} min"
    return float(mean), None


def add_event(cur, art, dose_an=None, ausloeser=None, mittel_c=None, text=None) -> None:
    cur.execute("INSERT INTO traenke_ereignis (art, dose_an, ausloeser, mittel_c, text) VALUES (%s, %s, %s, %s, %s)",
                (art, dose_an, ausloeser, mittel_c, text))


async def plug_run(cfg: dict, decide) -> dict:
    """Liest die Dose, lässt decide(ist) das Soll bestimmen, schaltet bei Abweichung und liest Leistung und Tagesverbrauch."""
    client = ApiClient(cfg["tapo"]["user"], cfg["tapo"]["password"])
    plug = await client.p110(cfg["tapo"]["ip"])
    info = await plug.get_device_info()
    before = info.device_on
    target = decide(before)
    switched = False
    if target is not None and target != before:
        await (plug.on() if target else plug.off())
        info = await plug.get_device_info()
        if info.device_on != target:
            raise RuntimeError(f"Schaltbefehl {onoff(target)} ohne Wirkung")
        switched = True
    power = await plug.get_current_power()
    energy = await plug.get_energy_usage()
    return {"before": before, "dose_an": info.device_on, "switched": switched,
            "leistung_w": float(power.current_power), "wh": int(energy.today_energy),
            "laufzeit_min": int(energy.today_runtime)}


def main() -> None:
    cfg = load_config()
    logging.basicConfig(filename=cfg["log_file"], level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    now = datetime.now().astimezone()

    con = psycopg2.connect(host=cfg["db"]["host"], dbname=cfg["db"]["name"],
                           user=cfg["db"]["user"], password=cfg["db"]["password"])
    cur = con.cursor()
    cur.execute("SELECT t_ein, t_aus, reset_zeit FROM traenke_einstellung WHERE id = 1")
    t_ein, t_aus, reset_zeit = cur.fetchone()
    cur.execute("SELECT modus, gueltig_bis FROM traenke_modus WHERE id = 1")
    modus, gueltig_bis = cur.fetchone()
    cur.execute("""SELECT soll_an, dose_an, nodata_seit, nodata_gemeldet,
                          dose_fehlversuche, dose_fehler_seit, dose_gemeldet
                     FROM traenke_status WHERE id = 1""")
    soll_an, dose_an_alt, nodata_seit, nodata_gemeldet, fehlversuche, fehler_seit, dose_gemeldet = cur.fetchone()

    # 1. Temperatur
    mittel, reason = read_temperature(cur)
    if mittel is not None:
        if nodata_gemeldet:
            dauer = fmt_min(now - nodata_seit)
            notify(cfg, "INFO", f"Temperatur wieder verfügbar ({mittel:.1f} °C) nach {dauer}.")
            add_event(cur, "behoben", mittel_c=mittel, text=f"Temperatur wieder verfügbar nach {dauer}")
            log.info(f"Temperatur wieder verfügbar nach {dauer}")
        nodata_seit, nodata_gemeldet = None, False
    else:
        if nodata_seit is None:
            nodata_seit = now
            log.warning(f"Keine gültige Temperatur: {reason}")
        if not nodata_gemeldet and now - nodata_seit >= timedelta(minutes=cfg.get("nodata_notify_min", NODATA_NOTIFY_MIN)):
            text = f"Keine gültige Temperatur seit {fmt_min(now - nodata_seit)} ({reason}). Automatik hält {onoff(soll_an)}."
            notify(cfg, "BLOCKED", text)
            add_event(cur, "fehler", text=text)
            log.warning(text)
            nodata_gemeldet = True

    # 2. Automatik
    if mittel is not None:
        if mittel < t_ein:
            soll_an = True
        elif mittel > t_aus:
            soll_an = False

    # 3. Ablauf des Handbetriebs
    if modus != "auto" and now >= gueltig_bis:
        cur.execute("UPDATE traenke_modus SET modus = 'auto', dauer = NULL, gueltig_bis = NULL, "
                    "ausloeser = 'reset', gesetzt_um = now() WHERE id = 1")
        add_event(cur, "reset", ausloeser="reset", mittel_c=mittel, text=f"Handbetrieb {modus} beendet, Automatik")
        log.info(f"Handbetrieb {modus} beendet, zurück auf Automatik")
        modus = "auto"

    # 4.-5. Dose
    extern = {}

    def decide(ist):
        nonlocal modus
        # an der App vorbei geschaltet: Ist weicht vom Stand nach dem letzten Lauf ab
        if dose_an_alt is not None and ist != dose_an_alt:
            modus = "an" if ist else "aus"
            extern["bis"] = next_daily_reset(now, reset_zeit)
            return None
        if modus == "an":
            return True
        if modus == "aus":
            return False
        return soll_an

    dose_ok = False
    dose_an = dose_an_alt
    try:
        res = asyncio.run(asyncio.wait_for(plug_run(cfg, decide), PLUG_TIMEOUT_S))
        dose_ok, dose_an = True, res["dose_an"]
        if extern:
            cur.execute("UPDATE traenke_modus SET modus = %s, dauer = 'tag', gueltig_bis = %s, "
                        "ausloeser = 'extern', gesetzt_um = now() WHERE id = 1", (modus, extern["bis"]))
            add_event(cur, "extern", dose_an=dose_an, ausloeser="extern", mittel_c=mittel,
                      text=f"an der App vorbei {onoff(dose_an)} geschaltet, Handbetrieb bis {extern['bis']:%d.%m. %H:%M}")
            log.info(f"Extern {onoff(dose_an)} geschaltet, Handbetrieb bis {extern['bis']:%d.%m. %H:%M}")
        if res["switched"]:
            ausloeser = "auto" if modus == "auto" else "app"
            mtext = f", Mittel {mittel:.1f} °C" if mittel is not None else ""
            add_event(cur, "schalten", dose_an=dose_an, ausloeser=ausloeser, mittel_c=mittel,
                      text=f"Heizung {onoff(dose_an)} ({'Automatik' if modus == 'auto' else 'Handbetrieb'}{mtext})")
            log.info(f"Heizung {onoff(dose_an)} ({modus}{mtext})")
        cur.execute("""INSERT INTO traenke_verbrauch_tag (datum, wh, laufzeit_min) VALUES (current_date, %s, %s)
                       ON CONFLICT (datum) DO UPDATE SET wh = EXCLUDED.wh, laufzeit_min = EXCLUDED.laufzeit_min""",
                    (res["wh"], res["laufzeit_min"]))
        cur.execute("UPDATE traenke_status SET leistung_w = %s WHERE id = 1", (res["leistung_w"],))
        if dose_gemeldet:
            dauer = fmt_min(now - fehler_seit)
            notify(cfg, "INFO", f"Steckdose wieder erreichbar nach {dauer}, Heizung {onoff(dose_an)}.")
            add_event(cur, "behoben", dose_an=dose_an, text=f"Steckdose wieder erreichbar nach {dauer}")
            log.info("Steckdose wieder erreichbar")
        fehlversuche, fehler_seit, dose_gemeldet = 0, None, False
    except Exception as e:
        err = str(e) or type(e).__name__
        log.error(f"Steckdose: {err}")
        fehlversuche += 1
        if fehler_seit is None:
            fehler_seit = now
        if not dose_gemeldet and fehlversuche >= cfg.get("plug_fail_notify_runs", PLUG_FAIL_NOTIFY_RUNS):
            text = f"Steckdose nicht erreichbar / Schalten fehlgeschlagen ({err})."
            notify(cfg, "BLOCKED", text)
            add_event(cur, "fehler", text=text)
            dose_gemeldet = True

    cur.execute("""UPDATE traenke_status SET aktualisiert_um = now(), soll_an = %s, dose_an = %s, mittel_c = %s,
                          temp_ok = %s, dose_ok = %s, nodata_seit = %s, nodata_gemeldet = %s,
                          dose_fehlversuche = %s, dose_fehler_seit = %s, dose_gemeldet = %s
                    WHERE id = 1""",
                (soll_an, dose_an, mittel, mittel is not None, dose_ok, nodata_seit, nodata_gemeldet,
                 fehlversuche, fehler_seit, dose_gemeldet))
    con.commit()
    con.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        logging.exception("Watchdog-Lauf abgebrochen")
        sys.exit(f"traenke_watchdog: {e}")
