"""Rooktest voor de Nieuwjaarsregels (genre NewYear) in de playlist-SQL.

Draaien vanaf de repo-root:  python3 tools/test_newyear_rules.py

Er wordt een kleine synthetische LMS-database in .tmp/newyear_test/ gebouwd
(library.db + persist.db) met daarin:
- gewone nummers (Hits / Oldies, 1985, rating 3 ster)
- id 100: genre NewYear (en verder niets), 5 ster
- id 101: genre NewYear + Kerst, 5 ster
- id 102: genre Kerst, 5 ster
- id 103: genre Kerst + Hits, 5 ster (moet buiten december gewoon mee mogen)

Daarna wordt elke playlist-SQL op drie "dagen" gedraaid door de datumfunctie
in de SQL te vervangen door een vaste dag:
- 22 november (buiten de seizoenen): geen enkel NewYear-nummer en geen pure
  kersttrack, maar de kersthit (103) mag wel mee
- 20 december: alleen de nummers die ook Kerst zijn (101, 102, 103), nooit 100
- 1 januari: 100 en 101 mogen mee, maar nooit samen in één selectie

Tot slot wordt de engine zelf getest: genre_rules moet herhaling binnen een
sessie toestaan (exempt_from_history) en hooguit één NewYear-nummer tegelijk
in de wachtrij zetten (max_in_queue).

Schrijft alleen in .tmp/ (gitignored).
"""
import dataclasses
import json
import sqlite3
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import playlist_engine as pe  # noqa: E402

TMP = REPO / ".tmp" / "newyear_test"
DATE_FN = "strftime('%m-%d', 'now', 'localtime')"

FAILURES = []


def check(condition: bool, message: str) -> None:
    if condition:
        return
    FAILURES.append(message)
    print(f"FAIL: {message}")


def build_database() -> tuple:
    TMP.mkdir(parents=True, exist_ok=True)
    library_db = TMP / "library.db"
    persist_db = TMP / "persist.db"
    for path in (library_db, persist_db):
        if path.exists():
            path.unlink()

    now = int(time.time())
    library = sqlite3.connect(library_db)
    library.executescript(
        """
        create table tracks (
            id integer primary key, title text, url text, urlmd5 text,
            secs real, bpm integer, year integer, audio integer,
            primary_artist integer
        );
        create table contributors (id integer primary key, name text);
        create table genres (id integer primary key, name text);
        create table genre_track (track integer, genre integer);
        create table contributor_track (track integer, contributor integer);
        create table customtagimporter_track_attributes (track integer, attr text, value text);
        create table dynamicplaylist_history (id integer, client text);
        """
    )
    library.executemany(
        "insert into contributors (id, name) values (?, ?)",
        [(3, "LUCARIX")]
        + [(9 + track_id, f"Artiest {track_id}") for track_id in range(1, 21)]
        + [(30, "Artiest Nieuwjaar"), (31, "Artiest Nieuwjaar 2"), (32, "Artiest Kerst"), (33, "Artiest Kersthit")],
    )
    library.executemany(
        "insert into genres (id, name) values (?, ?)",
        [
            (1, "Hits"), (2, "Kerst"), (3, "NewYear"), (4, "Oldies"), (5, "Party"),
            (6, "Summer"), (7, "Spaans"), (8, "Nederlandstalig"), (9, "Love"),
            (10, "Sinterklaas"),
        ],
    )

    tracks = []
    genres = []
    for track_id in range(1, 11):
        tracks.append((track_id, f"Hit {track_id}", f"file:///{track_id}.mp3", f"md5-{track_id}", 200.0, 118, 1985, 1, 9 + track_id))
        genres.append((track_id, 1))
    for track_id in range(11, 21):
        tracks.append((track_id, f"Oldie {track_id}", f"file:///{track_id}.mp3", f"md5-{track_id}", 210.0, 112, 1985, 1, 9 + track_id))
        genres.append((track_id, 4))
    tracks.extend(
        [
            (100, "Happy New Year", "file:///100.mp3", "md5-100", 240.0, 120, 1985, 1, 30),
            (101, "New Year's Day", "file:///101.mp3", "md5-101", 240.0, 118, 1985, 1, 31),
            (102, "Last Christmas", "file:///102.mp3", "md5-102", 240.0, 118, 1985, 1, 32),
            # 103: hit die ook Kerst is -> moet buiten december gewoon mee mogen.
            (103, "Kersthit", "file:///103.mp3", "md5-103", 200.0, 128, 2024, 1, 33),
            # 104: sinterklaasnummer, ongerateerd (zoals alle 19 in de echte DB).
            (104, "Sinterklaaslied", "file:///104.mp3", "md5-104", 200.0, 120, 2024, 1, 34),
        ]
    )
    genres.extend([(100, 3), (101, 3), (101, 2), (102, 2), (103, 2), (103, 1), (104, 10)])
    library.executemany(
        "insert into tracks (id, title, url, urlmd5, secs, bpm, year, audio, primary_artist) "
        "values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        tracks,
    )
    library.executemany("insert into genre_track (track, genre) values (?, ?)", genres)
    library.executemany(
        "insert into contributor_track (track, contributor) values (?, ?)",
        [(100, 30), (101, 31), (102, 32), (103, 33), (104, 34)],
    )
    library.commit()
    library.close()

    persist = sqlite3.connect(persist_db)
    persist.executescript(
        """
        create table tracks_persistent (
            urlmd5 text primary key, rating integer, playCount integer, lastPlayed integer
        );
        """
    )
    rows = []
    for track_id in range(1, 21):
        rows.append((f"md5-{track_id}", 60, 10, now - 200000))
    rows.extend(
        [
            ("md5-100", 100, 0, None),
            ("md5-101", 100, 0, None),
            ("md5-102", 100, 0, None),
            ("md5-103", 100, 0, None),
            # Ongerateerd, net als de echte sinterklaasnummers.
            ("md5-104", 0, 0, None),
        ]
    )
    persist.executemany(
        "insert into tracks_persistent (urlmd5, rating, playCount, lastPlayed) values (?, ?, ?, ?)",
        rows,
    )
    persist.commit()
    persist.close()
    return library_db, persist_db


def connect(library_db: Path, persist_db: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(library_db)
    connection.row_factory = sqlite3.Row
    connection.execute("attach database ? as persist", (str(persist_db),))
    return connection


def sql_for(playlist: str, day: str) -> str:
    text = (REPO / f"{playlist}.sql").read_text(encoding="utf-8")
    return pe.flatten_sql(text).replace(DATE_FN, f"'{day}'")


def run_sample(connection: sqlite3.Connection, sql: str) -> int:
    rows = connection.execute(f"{sql} limit 1").fetchall()
    return int(rows[0][0]) if rows else 0


def run_full(connection: sqlite3.Connection, sql: str) -> list:
    return [int(row[0]) for row in connection.execute(sql).fetchall()]


def set_last_played(persist_db: Path, urlmd5: str, value) -> None:
    persist = sqlite3.connect(persist_db)
    persist.execute("update tracks_persistent set lastPlayed = ? where urlmd5 = ?", (value, urlmd5))
    persist.commit()
    persist.close()


def test_seasonal_gate(connection: sqlite3.Connection) -> None:
    """Buiten 1 januari: geen NewYear-only nummer; NewYear+Kerst volgt Kerst."""
    for playlist in ("DagMix", "AvondMix", "80sMix", "OldiesMix", "HitsMix"):
        sql = sql_for(playlist, "11-22")
        seen = {run_sample(connection, sql) for _ in range(40)}
        check(100 not in seen, f"{playlist} op 22 nov: NewYear-only nummer 100 speelde mee")
        check(101 not in seen, f"{playlist} op 22 nov: kerstnummer 101 speelde mee")
        check(102 not in seen, f"{playlist} op 22 nov: kerstnummer 102 speelde mee")

    # KerstMix speelt altijd kerst, maar het NewYear-nummer hoort daar niet.
    sql = sql_for("KerstMix", "11-22")
    seen = {run_sample(connection, sql) for _ in range(20)}
    check(100 not in seen, "KerstMix op 22 nov: NewYear-only nummer 100 speelde mee")
    check(seen <= {101, 102, 103}, f"KerstMix op 22 nov: onverwachte ids {sorted(seen)}")

    # 25 december (100% kerst): het nummer met Kerst + NewYear volgt de kerstregels.
    for playlist in ("DagMix", "AvondMix"):
        sql = sql_for(playlist, "12-25")
        seen = {run_sample(connection, sql) for _ in range(40)}
        check(100 not in seen, f"{playlist} op 25 dec: NewYear-only nummer 100 speelde mee")
        check(seen <= {101, 102, 103}, f"{playlist} op 25 dec: onverwachte ids {sorted(seen)}")
        check(bool(seen & {101, 102, 103}), f"{playlist} op 25 dec: geen kerstnummers gekozen")

    sql = sql_for("KerstMix", "12-20")
    seen = {run_sample(connection, sql) for _ in range(20)}
    check(seen == {101, 102, 103}, f"KerstMix op 20 dec: verwacht 101/102/103, kreeg {sorted(seen)}")

    # 1 januari: een kerstnummer met NewYear mag mee, een puur kerstnummer niet.
    sql = sql_for("DagMix", "01-01")
    seen = {run_sample(connection, sql) for _ in range(200)}
    check(100 in seen or 101 in seen, "DagMix op 1 jan: geen enkel Nieuwjaarsnummer gekozen")
    check(102 not in seen, "DagMix op 1 jan: puur kerstnummer 102 speelde mee")


def test_newyear_rotation(connection: sqlite3.Connection, persist_db: Path) -> None:
    """Op 1 januari: nooit twee Nieuwjaarsnummers in één selectie, om de beurt."""
    sql = sql_for("DagMix", "01-01")
    for _ in range(30):
        result = run_full(connection, sql)
        newyear_hits = [track_id for track_id in result if track_id in (100, 101)]
        check(len(newyear_hits) <= 1, f"1 jan: twee Nieuwjaarsnummers in één selectie: {newyear_hits}")

    # Beide recent gespeeld -> de pool valt stil (geen Nieuwjaarsnummer).
    now = int(time.time())
    set_last_played(persist_db, "md5-100", now - 60)
    set_last_played(persist_db, "md5-101", now - 120)
    for _ in range(10):
        result = run_full(connection, sql)
        check(not ({100, 101} & set(result)), "1 jan: Nieuwjaarsnummer binnen de minimumafstand opnieuw gekozen")

    # Eén nummer net gespeeld (binnen de minimumafstand): ook het andere
    # nummer moet wachten, ook al is dat zelf lang genoeg geleden.
    set_last_played(persist_db, "md5-100", now - 600)
    set_last_played(persist_db, "md5-101", now - 7200)
    for _ in range(10):
        result = run_full(connection, sql)
        check(not ({100, 101} & set(result)), "1 jan: tweede nummer kwam binnen de minimumafstand toch langs")

    # 100 speelde 40 min geleden, 101 50 min -> 101 is het langst geleden.
    set_last_played(persist_db, "md5-100", now - 2400)
    set_last_played(persist_db, "md5-101", now - 3000)
    candidates = set()
    for _ in range(30):
        result = run_full(connection, sql)
        candidates |= {track_id for track_id in result if track_id in (100, 101)}
    check(candidates == {101}, f"1 jan rotatie: verwacht alleen 101, kreeg {sorted(candidates)}")

    # 100 speelde 70 min geleden, 101 een uur -> 100 is nu het langst geleden.
    set_last_played(persist_db, "md5-100", now - 4200)
    set_last_played(persist_db, "md5-101", now - 4000)
    candidates = set()
    for _ in range(30):
        result = run_full(connection, sql)
        candidates |= {track_id for track_id in result if track_id in (100, 101)}
    check(candidates == {100}, f"1 jan rotatie: verwacht alleen 100, kreeg {sorted(candidates)}")


def test_theme_playlist_january(connection: sqlite3.Connection) -> None:
    """Een themaplaylist zonder Nieuwjaarspool mag het nummer op 1 jan wel draaien."""
    sql = sql_for("80sMix", "01-01")
    seen = {run_sample(connection, sql) for _ in range(200)}
    check(100 in seen, "80sMix op 1 jan: NewYear-nummer 100 kwam nooit langs")


def test_hits_priority(connection: sqlite3.Connection) -> None:
    """Genre Hits wint van de genre-filters, maar niet van de playlist-selectie."""
    for playlist in ("DagMix", "AvondMix", "HitsMix", "PartyMix", "SummerMix", "KerstMix"):
        seen = set(run_full(connection, sql_for(playlist, "11-22")))
        check(103 in seen, f"{playlist} op 22 nov: kersthit 103 speelde niet mee")
        if playlist != "KerstMix":
            check(102 not in seen, f"{playlist} op 22 nov: pure kersttrack 102 speelde mee")

    # De hits-uitzondering gaat alleen over genres: het jaartal en het thema
    # van de playlist blijven gewoon filteren.
    for playlist in ("80sMix", "OldiesMix", "SpaansMix"):
        seen = set(run_full(connection, sql_for(playlist, "11-22")))
        check(103 not in seen, f"{playlist}: kersthit 103 hoort hier niet (thema-selectie)")


def test_christmas_schedule(connection: sqlite3.Connection) -> None:
    """Het kerstaandeel loopt geleidelijk op; lees het direct uit de SQL."""
    schedule = {
        "11-30": 0.00, "12-01": 0.15, "12-04": 0.15, "12-05": 0.00,
        "12-06": 0.20, "12-08": 0.20, "12-09": 0.30, "12-11": 0.30,
        "12-12": 0.40, "12-14": 0.40, "12-15": 0.50, "12-20": 0.50,
        "12-21": 0.70, "12-24": 0.70, "12-25": 1.00, "12-26": 1.00, "12-27": 0.00,
    }
    for day, expected in schedule.items():
        if day.startswith("12-") and day <= "12-20":
            check(expected <= 0.50, f"{day}: kerstaandeel {expected} mag niet boven 0,50")
    for playlist in ("DagMix", "AvondMix", "SummerMix"):
        for day, expected in schedule.items():
            text = sql_for(playlist, day)
            head = text.split("genre_flags as (")[0].strip().rstrip(",").strip()
            actual = float(
                connection.execute(head + " select christmas_share from settings").fetchone()[0]
            )
            check(
                abs(actual - expected) < 1e-9,
                f"{playlist} op {day}: kerstaandeel {actual}, verwacht {expected}",
            )


def test_sinterklaas_schedule(connection: sqlite3.Connection, persist_db: Path) -> None:
    """5 december: 20% overdag, 50% 's avonds, en na 90 min mag een nummer terug."""
    # Aandeel direct uit de SQL (deterministisch).
    expected = {"12-04": 0.00, "12-05": 0.20, "12-06": 0.00}
    for day, share in expected.items():
        text = sql_for("DagMix", day)
        head = text.split("genre_flags as (")[0].strip().rstrip(",").strip()
        actual = float(connection.execute(head + " select sinterklaas_share from settings").fetchone()[0])
        check(abs(actual - share) < 1e-9, f"DagMix op {day}: sinterklaasaandeel {actual}, verwacht {share}")
    for day, share in {"12-04": 0.00, "12-05": 0.50}.items():
        text = sql_for("AvondMix", day)
        head = text.split("genre_flags as (")[0].strip().rstrip(",").strip()
        actual = float(connection.execute(head + " select sinterklaas_share from settings").fetchone()[0])
        check(abs(actual - share) < 1e-9, f"AvondMix op {day}: sinterklaasaandeel {actual}, verwacht {share}")

    # Buiten 5 december doet het nummer niet mee, ook al is het ongerateerd.
    for playlist in ("DagMix", "AvondMix"):
        set_last_played(persist_db, "md5-104", None)
        seen = {run_sample(connection, sql_for(playlist, "12-04")) for _ in range(120)}
        check(104 not in seen, f"{playlist} op 4 dec: sinterklaasnummer 104 speelde mee")

    # Op 5 december: ongerateerd sinterklaasnummer mag mee.
    for playlist in ("DagMix", "AvondMix"):
        sql = sql_for(playlist, "12-05")
        chosen = sum(1 for _ in range(150) if run_sample(connection, sql) == 104)
        check(chosen > 0, f"{playlist} op 5 dec: sinterklaasnummer 104 nooit gekozen")

    # 4 uur geleden gespeeld -> mag op 5 december terugkomen (afstand 90 min).
    now = int(time.time())
    set_last_played(persist_db, "md5-104", now - 4 * 3600)
    sql = sql_for("AvondMix", "12-05")
    chosen = sum(1 for _ in range(150) if run_sample(connection, sql) == 104)
    check(chosen > 0, "AvondMix op 5 dec: nummer van 4 uur geleden komt niet terug")

    # 20 minuten geleden gespeeld -> nog even wachten.
    set_last_played(persist_db, "md5-104", now - 20 * 60)
    seen = {run_sample(connection, sql) for _ in range(150)}
    check(104 not in seen, "AvondMix op 5 dec: nummer van 20 minuten geleden speelt alweer mee")

    set_last_played(persist_db, "md5-104", None)


def test_engine_genre_rules(library_db: Path, persist_db: Path) -> None:
    """Engine: herhaling binnen een sessie + maximaal één in de wachtrij."""
    playlists_dir = TMP / "playlists"
    playlists_dir.mkdir(exist_ok=True)
    (playlists_dir / "DagMix.sql").write_text(sql_for("DagMix", "01-01"), encoding="utf-8")

    config_path = TMP / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "api": {"host": "127.0.0.1", "port": 0, "token": "test"},
                "lms": {"base_url": "http://127.0.0.1:9000", "library_db": str(library_db), "persist_db": str(persist_db)},
                "engine": {"playlists_dir": str(playlists_dir), "auto_discover_playlists": True, "state_db": str(TMP / "state.db")},
                "playlists": {"DagMix": {"sql_file": "DagMix.sql", "initial_count": 20, "topup_count": 10}},
                "genre_rules": {
                    "NewYear": {"exempt_from_history": True, "max_in_queue": 1},
                    "Sinterklaas": {"exempt_from_min_rating": True},
                },
            }
        ),
        encoding="utf-8",
    )
    config = pe.EngineConfig.load(config_path)
    check(config.genre_rules.get("newyear", {}).get("max_in_queue") == 1, "config: genre_rules niet geparsed")
    check(
        pe.EngineConfig._parse_genre_rules({"New Year": 0})["newyear"]
        == {
            "exempt_from_history": True,
            "max_in_queue": 0,
            "exempt_from_min_rating": False,
            "exempt_from_tempo_rules": False,
        },
        "config: korte vorm van genre_rules niet ondersteund",
    )
    check(
        pe.EngineConfig._parse_genre_rules({"Sinterklaas": {"exempt_from_min_rating": True}})["sinterklaas"][
            "exempt_from_min_rating"
        ]
        is True,
        "config: exempt_from_min_rating niet geparsed",
    )

    state_db = TMP / "state.db"
    if state_db.exists():
        state_db.unlink()
    store = pe.StateStore(state_db)
    selector = pe.TrackSelector(config, store)
    player = "aa:aa"

    # Genre Hits wint ook in de engine van een exclude_genre-regel.
    with_skip = dataclasses.replace(
        config,
        skip_rules=[
            {"kind": "exclude_genre", "value": "Karaoke", "enabled": True},
            {"kind": "min_rating_stars", "value": 2.0, "enabled": True},
        ],
        genre_rules=pe.EngineConfig._parse_genre_rules(
            {"Sinterklaas": {"exempt_from_min_rating": True, "exempt_from_tempo_rules": True}}
        ),
    )
    skip_selector = pe.TrackSelector(with_skip, store)
    check(skip_selector._passes_skip_rules({"genres": ["Karaoke"], "rating": 100}) is False,
          "engine: Karaoke wordt niet geweerd")
    check(skip_selector._passes_skip_rules({"genres": ["Karaoke", "Hits"], "rating": 100}) is True,
          "engine: hit met Karaoke wordt nog steeds geweerd")
    # Sinterklaas: de SQL staat ongerateerde nummers op 5 december toe, dus de
    # ratingregel van de engine mag ze niet alsnog weggooien.
    check(skip_selector._passes_skip_rules({"genres": ["Sinterklaas"], "rating": 0}) is True,
          "engine: ongerateerd Sinterklaasnummer wordt weggefilterd")
    check(skip_selector._passes_skip_rules({"genres": ["Sinterklaas", "Kerst"], "rating": 0}) is True,
          "engine: Sinterklaas+Kerst zonder rating wordt weggefilterd")
    check(skip_selector._passes_skip_rules({"genres": ["Hits"], "rating": 0}) is False,
          "engine: ongerateerd nummer zonder uitzondering komt er wel door")
    check(skip_selector._passes_skip_rules({"genres": [], "rating": 0}) is False,
          "engine: ongerateerd nummer zonder genre komt er wel door")
    check(skip_selector._passes_skip_rules({"genres": ["Sinterklaas", "Karaoke"], "rating": 0}) is False,
          "engine: genre-uitsluiting vervalt door de rating-uitzondering")

    # Avondmix-temporegel: bpm >= 135 zonder TEMPO-tag valt af, behalve voor
    # een genre met exempt_from_tempo_rules.
    fast_untagged = {"genres": ["Geen genre"], "tempo_has_tag": False, "bpm": 150, "rating": 80}
    sinter_fast = {"genres": ["Sinterklaas"], "tempo_has_tag": False, "bpm": 150, "rating": 0}
    check(skip_selector._passes_playlist_tempo_rules("AvondMix", fast_untagged) is False,
          "engine: AvondMix laat een snelle ongetagde track door")
    check(skip_selector._passes_playlist_tempo_rules("AvondMix", sinter_fast) is True,
          "engine: Sinterklaas wordt in AvondMix nog steeds door de temporegel geweerd")
    check(skip_selector._passes_playlist_tempo_rules("DagMix", sinter_fast) is True,
          "engine: DagMix-temporegel blokkeert Sinterklaas")

    first = selector.choose_tracks("DagMix", player, 20, [])
    newyear_first = [track["id"] for track in first if track["id"] in (100, 101)]
    check(len(newyear_first) <= 1, f"engine: {len(newyear_first)} Nieuwjaarsnummers in één batch")

    # Blijf bijvullen tot er een Nieuwjaarsnummer in de wachtrij staat.
    queue_ids = [track["id"] for track in first]
    for _ in range(20):
        if [track_id for track_id in queue_ids if track_id in (100, 101)]:
            break
        more = selector.choose_tracks("DagMix", player, 20, queue_ids)
        queue_ids.extend(track["id"] for track in more)
    newyear_in_queue = [track_id for track_id in queue_ids if track_id in (100, 101)]
    check(len(newyear_in_queue) == 1, f"engine: verwacht één Nieuwjaarsnummer in de wachtrij, kreeg {newyear_in_queue}")

    # Zolang dat nummer in de wachtrij staat mag er geen tweede bij.
    for _ in range(5):
        more = selector.choose_tracks("DagMix", player, 10, queue_ids)
        check(
            not [track["id"] for track in more if track["id"] in (100, 101)],
            "engine: tweede Nieuwjaarsnummer toegevoegd terwijl er al één in de wachtrij staat",
        )
        queue_ids.extend(track["id"] for track in more)

    # Alleen het Nieuwjaarsnummer in de geschiedenis: het moet terug kunnen
    # komen (exempt_from_history). Zonder die regel blokkeert de sessie-
    # geschiedenis het nummer de rest van de sessie.
    store.add_history(player, "DagMix", newyear_in_queue)
    repeated = []
    for _ in range(30):
        again = selector.choose_tracks("DagMix", player, 20, [])
        repeated.extend(track["id"] for track in again if track["id"] in (100, 101))
        if repeated:
            break
    check(bool(repeated), "engine: Nieuwjaarsnummer kwam niet terug binnen dezelfde sessie (exempt_from_history werkt niet)")


def main() -> int:
    library_db, persist_db = build_database()
    connection = connect(library_db, persist_db)

    test_seasonal_gate(connection)
    # Eerst de themaplaylist: die gebruikt de gewone tier-cooldown, dus de
    # lastPlayed-waarden die de rotatietest hierna zet mogen nog niet gelden.
    test_theme_playlist_january(connection)
    test_hits_priority(connection)
    test_christmas_schedule(connection)
    test_newyear_rotation(connection, persist_db)
    test_sinterklaas_schedule(connection, persist_db)

    # Alle SQL-bestanden moeten in elk geval uitvoerbaar zijn.
    for sql_path in sorted(REPO.glob("*.sql")):
        for day in ("11-22", "12-20", "01-01", "12-05"):
            try:
                connection.execute(sql_for(sql_path.stem, day) + " limit 1").fetchall()
            except sqlite3.Error as exc:
                check(False, f"{sql_path.name} ({day}) gaf een SQL-fout: {exc}")

    connection.close()
    test_engine_genre_rules(library_db, persist_db)

    if FAILURES:
        print(f"\n{len(FAILURES)} controle(s) mislukt.")
        return 1
    print("\nAlle Nieuwjaarscontroles geslaagd.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
