<?php
// api.php — JSON-Schnittstelle der Vogeltränken-App: Zustand lesen (GET), Betrieb und Einstellungen schreiben (POST)
// Modified: [2026-11-28 15:40] - Erstfassung: Zustand, Verbrauchssummen, Betrieb an/aus/auto mit Ende, Einstellungen
// Modified: [2026-11-29 08:40] - Monats- und Gesamtverbrauch in Wh, Strompreis aus config.json für den Kostenzähler
//
// Die App spricht nie mit der Steckdose. Sie schreibt Wünsche in die DB, der Watchdog
// führt sie beim nächsten Lauf aus und meldet den Stand in traenke_status zurück.

declare(strict_types=1);

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');

const CONFIG_FILE = '/etc/traenke/config.json';
const TZ = 'Europe/Berlin';

function antwort(array $daten, int $code = 200): never
{
    http_response_code($code);
    echo json_encode($daten, JSON_UNESCAPED_UNICODE);
    exit;
}

function config(): array
{
    static $cfg = null;
    return $cfg ??= json_decode((string)file_get_contents(CONFIG_FILE), true, 512, JSON_THROW_ON_ERROR);
}

function db(): PDO
{
    $cfg = config()['db'];
    $pdo = new PDO("pgsql:host={$cfg['host']};dbname={$cfg['name']}", $cfg['user'], $cfg['password'], [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
    ]);
    $pdo->exec("SET TIME ZONE '" . TZ . "'");
    return $pdo;
}

function iso(?string $ts): ?string
{
    return $ts === null ? null : (new DateTimeImmutable($ts))->setTimezone(new DateTimeZone(TZ))->format(DATE_ATOM);
}

function num(mixed $v): ?float
{
    return $v === null ? null : (float)$v;
}

// Ende des Handbetriebs: nächster Reset-Zeitpunkt (täglich) bzw. nächster Reset-Tag zur Reset-Zeit (wöchentlich)
function ende(string $resetZeit, int $resetTag, string $dauer): DateTimeImmutable
{
    $jetzt = new DateTimeImmutable('now', new DateTimeZone(TZ));
    [$h, $m] = array_map('intval', explode(':', $resetZeit));
    $t = $jetzt->setTime($h, $m);
    if ($dauer === 'tag') {
        return $t > $jetzt ? $t : $t->modify('+1 day');
    }
    $t = $t->modify('+' . (($resetTag - (int)$jetzt->format('N') + 7) % 7) . ' days');
    return $t > $jetzt ? $t : $t->modify('+7 days');
}

function zustand(PDO $pdo): array
{
    $e = $pdo->query("SELECT t_ein, t_aus, to_char(reset_zeit, 'HH24:MI') AS reset_zeit, reset_tag
                        FROM traenke_einstellung WHERE id = 1")->fetch();
    $m = $pdo->query("SELECT modus, dauer, gueltig_bis, ausloeser FROM traenke_modus WHERE id = 1")->fetch();
    $s = $pdo->query("SELECT aktualisiert_um, soll_an, dose_an, leistung_w, mittel_c, temp_ok, dose_ok
                        FROM traenke_status WHERE id = 1")->fetch();
    $v = $pdo->query("SELECT coalesce(sum(wh) FILTER (WHERE datum = current_date), 0) AS heute,
                             coalesce(sum(wh) FILTER (WHERE datum >= date_trunc('week', current_date)), 0) AS woche,
                             coalesce(sum(wh) FILTER (WHERE datum >= date_trunc('month', current_date)), 0) AS monat,
                             coalesce(sum(wh), 0) AS gesamt
                        FROM traenke_verbrauch_tag")->fetch();
    // Heizjahr 1.7.-30.6., angezeigt vom ersten bis zum letzten Tag mit Verbrauch
    $h = $pdo->query("SELECT coalesce(sum(wh), 0) AS wh,
                             min(datum) FILTER (WHERE wh > 0) AS von,
                             max(datum) FILTER (WHERE wh > 0) AS bis
                        FROM traenke_verbrauch_tag
                       WHERE datum >= make_date(extract(year FROM current_date)::int
                                                - CASE WHEN extract(month FROM current_date) < 7 THEN 1 ELSE 0 END, 7, 1)")->fetch();

    return [
        'einstellung' => [
            't_ein' => num($e['t_ein']),
            't_aus' => num($e['t_aus']),
            'reset_zeit' => $e['reset_zeit'],
            'reset_tag' => (int)$e['reset_tag'],
        ],
        'modus' => [
            'modus' => $m['modus'],
            'dauer' => $m['dauer'],
            'gueltig_bis' => iso($m['gueltig_bis']),
            'ausloeser' => $m['ausloeser'],
        ],
        'status' => [
            'aktualisiert_um' => iso($s['aktualisiert_um']),
            'soll_an' => $s['soll_an'],
            'dose_an' => $s['dose_an'],
            'leistung_w' => num($s['leistung_w']),
            'mittel_c' => num($s['mittel_c']),
            'temp_ok' => $s['temp_ok'],
            'dose_ok' => $s['dose_ok'],
        ],
        'verbrauch' => [
            'heute_kwh' => $v['heute'] / 1000,
            'woche_kwh' => $v['woche'] / 1000,
            'monat_kwh' => $v['monat'] / 1000,
            'heizperiode_kwh' => $h['wh'] / 1000,
            'heizperiode_von' => $h['von'],
            'heizperiode_bis' => $h['bis'],
            'gesamt_kwh' => $v['gesamt'] / 1000,
            'monat_wh' => (int)$v['monat'],
            'gesamt_wh' => (int)$v['gesamt'],
            'preis_ct_kwh' => num(config()['strompreis_ct_kwh'] ?? null),
        ],
        'jetzt' => (new DateTimeImmutable('now', new DateTimeZone(TZ)))->format(DATE_ATOM),
    ];
}

try {
    $pdo = db();

    if ($_SERVER['REQUEST_METHOD'] === 'GET') {
        antwort(zustand($pdo));
    }
    if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
        antwort(['fehler' => 'Methode nicht erlaubt'], 405);
    }

    $in = json_decode((string)file_get_contents('php://input'), true);
    if (!is_array($in)) {
        antwort(['fehler' => 'Ungültige Anfrage'], 400);
    }

    if (($in['aktion'] ?? '') === 'modus') {
        $modus = $in['modus'] ?? '';
        $dauer = $in['dauer'] ?? 'tag';
        if (!in_array($modus, ['auto', 'an', 'aus'], true) || !in_array($dauer, ['tag', 'woche'], true)) {
            antwort(['fehler' => 'Ungültiger Betrieb'], 400);
        }
        $pdo->beginTransaction();
        if ($modus === 'auto') {
            $pdo->exec("UPDATE traenke_modus SET modus = 'auto', dauer = NULL, gueltig_bis = NULL,
                               ausloeser = 'app', gesetzt_um = now() WHERE id = 1");
            $text = 'Betrieb: Automatik';
        } else {
            $e = $pdo->query("SELECT to_char(reset_zeit, 'HH24:MI') AS reset_zeit, reset_tag
                                FROM traenke_einstellung WHERE id = 1")->fetch();
            $bis = ende($e['reset_zeit'], (int)$e['reset_tag'], $dauer);
            $st = $pdo->prepare("UPDATE traenke_modus SET modus = ?, dauer = ?, gueltig_bis = ?,
                                        ausloeser = 'app', gesetzt_um = now() WHERE id = 1");
            $st->execute([$modus, $dauer, $bis->format(DATE_ATOM)]);
            $text = 'Betrieb: ' . ($modus === 'an' ? 'An' : 'Aus') . ' bis ' . $bis->format('d.m. H:i');
        }
        $st = $pdo->prepare("INSERT INTO traenke_ereignis (art, ausloeser, text) VALUES ('modus', 'app', ?)");
        $st->execute([$text]);
        $pdo->commit();
        antwort(zustand($pdo));
    }

    if (($in['aktion'] ?? '') === 'einstellung') {
        $zeit = (string)($in['reset_zeit'] ?? '');
        if (!preg_match('/^\d{2}:\d{2}$/', $zeit)) {
            antwort(['fehler' => 'Ungültige Uhrzeit'], 400);
        }
        $st = $pdo->prepare("UPDATE traenke_einstellung SET t_ein = ?, t_aus = ?, reset_zeit = ?, reset_tag = ?,
                                    geaendert_um = now() WHERE id = 1");
        try {
            $st->execute([(float)$in['t_ein'], (float)$in['t_aus'], $zeit, (int)$in['reset_tag']]);
        } catch (PDOException $ex) {
            // die Prüfregeln der Tabelle weisen unsinnige Werte ab
            antwort(['fehler' => 'Einstellung abgelehnt'], 400);
        }
        antwort(zustand($pdo));
    }

    antwort(['fehler' => 'Unbekannte Aktion'], 400);
} catch (Throwable $ex) {
    error_log('traenke/api.php: ' . $ex->getMessage());
    antwort(['fehler' => 'Serverfehler'], 500);
}
