-- schema.sql — Tabellen der Vogeltränken-Steuerung (Dokumentation, kein Migrationswerkzeug)
-- Modified: [2026-11-28 15:40] - Erstfassung: fünf Tabellen traenke_* in der Wetter-DB
--
-- Die Tabellen liegen in der Datenbank der Wetter-Pipeline (Schema public) neben
-- weather_readings, aus der der Watchdog das Temperaturmittel liest.
-- NICHT gegen eine Produktionsdatenbank ausführen; Änderungen laufen als einzelne
-- Statements in psql, diese Datei wird danach nachgezogen.

-- Einstellungen (genau eine Zeile)
CREATE TABLE traenke_einstellung (
    id           smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    t_ein        real NOT NULL DEFAULT 1.0 CHECK (t_ein BETWEEN -2 AND 10),     -- Mittel darunter: Heizung AN
    t_aus        real NOT NULL DEFAULT 3.0 CHECK (t_aus BETWEEN -2 AND 10),     -- Mittel darüber: Heizung AUS
    reset_zeit   time NOT NULL DEFAULT '22:00' CHECK (reset_zeit >= '20:00' OR reset_zeit <= '04:00'),
    reset_tag    smallint NOT NULL DEFAULT 7 CHECK (reset_tag BETWEEN 1 AND 7), -- ISO: 1 = Montag, 7 = Sonntag
    geaendert_um timestamptz NOT NULL DEFAULT now(),
    CHECK (t_aus - t_ein >= 1.0)
);

-- Betrieb (genau eine Zeile): auto oder Handbetrieb an/aus bis gueltig_bis
CREATE TABLE traenke_modus (
    id          smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    modus       text NOT NULL DEFAULT 'auto' CHECK (modus IN ('auto','an','aus')),
    dauer       text CHECK (dauer IN ('tag','woche')),
    gueltig_bis timestamptz,
    ausloeser   text NOT NULL DEFAULT 'app' CHECK (ausloeser IN ('app','extern','reset')),
    gesetzt_um  timestamptz NOT NULL DEFAULT now(),
    CHECK ((modus = 'auto') = (gueltig_bis IS NULL))
);

-- Stand nach dem letzten Watchdog-Lauf (genau eine Zeile)
CREATE TABLE traenke_status (
    id                smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    aktualisiert_um   timestamptz,
    soll_an           boolean,          -- Sollzustand der Automatik (Hysterese)
    dose_an           boolean,          -- Ist-Zustand der Dose
    leistung_w        real,
    mittel_c          real,             -- Mittel der Außentemperatur über 60 min
    temp_ok           boolean,
    dose_ok           boolean,
    nodata_seit       timestamptz,      -- Fehlerzustände für die Meldungen
    nodata_gemeldet   boolean NOT NULL DEFAULT false,
    dose_fehlversuche integer NOT NULL DEFAULT 0,
    dose_fehler_seit  timestamptz,
    dose_gemeldet     boolean NOT NULL DEFAULT false
);

-- Journal
CREATE TABLE traenke_ereignis (
    id        bigserial PRIMARY KEY,
    zeit      timestamptz NOT NULL DEFAULT now(),
    art       text NOT NULL CHECK (art IN ('schalten','modus','reset','extern','fehler','behoben')),
    dose_an   boolean,
    ausloeser text CHECK (ausloeser IN ('auto','app','extern','reset')),
    mittel_c  real,
    text      text
);
CREATE INDEX idx_traenke_ereignis_zeit ON traenke_ereignis (zeit DESC);

-- Tagesverbrauch laut Dose (Watchdog überschreibt den laufenden Tag)
CREATE TABLE traenke_verbrauch_tag (
    datum        date PRIMARY KEY,
    wh           integer NOT NULL,
    laufzeit_min integer NOT NULL
);

INSERT INTO traenke_einstellung DEFAULT VALUES;
INSERT INTO traenke_modus DEFAULT VALUES;
INSERT INTO traenke_status DEFAULT VALUES;
