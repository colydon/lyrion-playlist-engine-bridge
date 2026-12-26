"""Lokale rooktest voor /api/control en /api/zone met een nep-LMS.

Draaien vanaf de repo-root:  python3 tools/test_control_api.py
Schrijft alleen tijdelijke bestanden in .tmp/ (gitignored).
"""
import json
import logging
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import playlist_engine as pe  # noqa: E402

TMP = REPO / ".tmp"
TMP.mkdir(exist_ok=True)


class FakeLms(BaseHTTPRequestHandler):
    players = {
        "aa:aa": {"playerid": "aa:aa", "name": "Kantoor", "modelname": "CastBridge", "connected": 1, "power": 1, "isplaying": 0},
        "bb:bb": {"playerid": "bb:bb", "name": "Laptop", "modelname": "Squeezelite-X", "connected": 1, "power": 1, "isplaying": 1},
    }
    state = {
        "aa:aa": {"mode": "stop", "power": 1, "mixer volume": 40, "playlist_tracks": 0, "playlist_cur_index": 0, "time": 0, "duration": 0},
        "bb:bb": {"mode": "play", "power": 1, "mixer volume": 42, "playlist_tracks": 6, "playlist_cur_index": 1, "time": 12.0, "duration": 200.0},
    }
    # Wachtrij per speler, zodat insert en "playlist index" echt iets veranderen.
    queues = {
        "aa:aa": [101, 102, 103],
        "bb:bb": [201, 202, 203, 204, 205, 206],
    }
    commands = []
    frozen = False
    delay_insert = 0
    pending = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length).decode())
        ref, params = payload["params"][0], payload["params"][1]
        FakeLms.commands.append((ref, params))

        if params[0] == "players":
            body = {"result": {"count": 2, "players_loop": list(FakeLms.players.values())}}
        elif params[0] == "status":
            # Echte LMS antwoordt een onbekende speler (app dicht, toestel uit) met een
            # leeg resultaat; de engine ziet dat als "niet leesbaar".
            if ref not in FakeLms.state:
                body = {"result": []}
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            # Speelt de speler, dan loopt de tijd door; zo kan de engine meten of
            # er echt nog iets speelt (zie _is_playing_now).
            if FakeLms.state[ref].get("mode") == "play" and not FakeLms.frozen:
                FakeLms.state[ref]["time"] = round(float(FakeLms.state[ref].get("time") or 0) + 1.5, 2)
            # Een "trage" insert komt pas na een paar status-opvragingen in de wachtrij.
            for item in list(FakeLms.pending):
                item[2] -= 1
                if item[2] <= 0:
                    FakeLms.pending.remove(item)
                    position = int(FakeLms.state[item[0]].get("playlist_cur_index") or 0) + 1
                    FakeLms.queues.setdefault(item[0], []).insert(position, item[1])
            queue = FakeLms.queues.get(ref, [])
            loop = [{"playlist index": index, "id": track_id} for index, track_id in enumerate(queue[:20])]
            FakeLms.state[ref]["playlist_tracks"] = len(queue)
            body = {"result": dict(FakeLms.state[ref], connected=1, playlist_loop=loop)}
        elif params[0] == "playlistcontrol" and params[1] == "cmd:insert":
            track_id = int(str(params[2]).split(":")[-1])
            if FakeLms.delay_insert > 0:
                FakeLms.pending.append([ref, track_id, FakeLms.delay_insert])
                FakeLms.delay_insert = 0
            else:
                position = int(FakeLms.state[ref].get("playlist_cur_index") or 0) + 1
                FakeLms.queues.setdefault(ref, []).insert(position, track_id)
            body = {"result": {}}
        elif params[0] == "mixer" and params[1] == "volume":
            value = params[2]
            current = FakeLms.state[ref]["mixer volume"]
            new = current + int(value) if value[0] in "+-" else int(value)
            FakeLms.state[ref]["mixer volume"] = max(0, min(100, new))
            body = {"result": {}}
        elif params[0] == "mixer" and params[1] == "muting":
            current = FakeLms.state[ref]["mixer volume"]
            fake = {"toggle": None}
            if params[2] == "toggle":
                FakeLms.state[ref]["mixer volume"] = -abs(current) if current > 0 else abs(current)
            else:
                FakeLms.state[ref]["mixer volume"] = -abs(current) if params[2] == "1" else abs(current)
            body = {"result": {}}
        elif params[0] == "pause":
            FakeLms.state[ref]["mode"] = "pause" if params[1] == "1" else "play"
            body = {"result": {}}
        elif params[0] == "play":
            FakeLms.state[ref]["mode"] = "play"
            body = {"result": {}}
        elif params[0] == "playlist" and params[1] == "index":
            step = str(params[2])
            current = int(FakeLms.state[ref].get("playlist_cur_index") or 0)
            if step.startswith(("+", "-")):
                FakeLms.state[ref]["playlist_cur_index"] = current + int(step)
            else:
                FakeLms.state[ref]["playlist_cur_index"] = int(step)
            body = {"result": {}}
        else:
            body = {"result": {}}

        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


def build_engine(port: int) -> pe.PlaylistEngineApp:
    library_db = TMP / "test_library.db"
    if library_db.exists():
        library_db.unlink()
    library = sqlite3.connect(library_db)
    library.executescript(
        """
        create table tracks (id integer primary key, title text, audio integer);
        insert into tracks (id, title, audio) values (4242, 'Omroepbericht', 1);
        insert into tracks (id, title, audio) values (5150, 'Deurbel', 1);
        """
    )
    library.commit()
    library.close()

    config_path = TMP / "test_engine_config.json"
    config_path.write_text(
        json.dumps(
            {
                "api": {"host": "127.0.0.1", "port": 0, "token": "x"},
                "lms": {
                    "base_url": f"http://127.0.0.1:{port}",
                    "library_db": str(library_db),
                    "persist_db": str(TMP / "test_persist.db"),
                },
                "engine": {
                    "playlists_dir": str(REPO),
                    "auto_discover_playlists": False,
                    "state_db": str(TMP / "test_state.db"),
                },
                "rooms": {
                    "Kantoor": {"players": ["Kantoor", "Laptop"], "default": "Kantoor", "volume_step": 5},
                    "Zolder": ["Niemand"],
                },
            }
        ),
        encoding="utf-8",
    )
    state_db = TMP / "test_state.db"
    if state_db.exists():
        state_db.unlink()
    return pe.PlaylistEngineApp(pe.EngineConfig.load(config_path))


def check(label, condition, extra=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {extra}" if extra else ""))
    if not condition:
        raise SystemExit(1)


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeLms)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]

    app = build_engine(port)
    manager = app.session_manager

    zone = manager.zone_state("Kantoor")
    check("zone kiest de spelende speler", zone["player_name"] == "Laptop", zone["resolved_by"])
    check("zone leest volume", zone["volume"] == 42 and zone["muted"] is False, str(zone["volume"]))

    result = manager.control_player("volume_up", room="Kantoor")
    check("volume_up -> 47", result["volume"] == 47, str(result["volume"]))
    absolute = ("bb:bb", ["mixer", "volume", "47"]) in FakeLms.commands
    check("volume_up stuurt absolute waarde", absolute, str(FakeLms.commands[-3:]))

    result = manager.control_player("volume", room="Kantoor", delta=-10)
    check("volume delta -10 -> 37", result["volume"] == 37, str(result["volume"]))

    result = manager.control_player("mute", room="Kantoor")
    check("mute -> muted True", result["muted"] is True and result["volume"] == 37, str(result["muted"]))

    result = manager.control_player("mute", room="Kantoor")
    check("mute nog eens -> unmuted", result["muted"] is False, str(result["muted"]))

    result = manager.control_player("play_pause", room="Kantoor")
    check("play_pause tijdens play -> paused", result["paused"] is True, str(result["mode"]))
    result = manager.control_player("play_pause", room="Kantoor")
    check("play_pause nog eens -> playing", result["playing"] is True, str(result["mode"]))

    before = FakeLms.state["bb:bb"]["playlist_cur_index"]
    result = manager.control_player("next", room="Kantoor")
    check("next -> index +1", FakeLms.state["bb:bb"]["playlist_cur_index"] == before + 1, str(FakeLms.state["bb:bb"]["playlist_cur_index"]))
    check("next markeert remote skip", "bb:bb" in manager._expected_skip_until)

    # Aankondiging: één verzoek, alleen op spelende spelers.
    FakeLms.state["aa:aa"]["mode"] = "stop"
    FakeLms.state["bb:bb"]["mode"] = "play"
    FakeLms.commands.clear()
    announcement = manager.announce_track(4242)
    check(
        "announce zet het nummer op de spelende speler",
        [item["player_id"] for item in announcement["inserted"]] == ["bb:bb"],
        str(announcement["inserted"]),
    )
    check(
        "announce slaat de stilstaande speler over",
        [item["player_id"] for item in announcement["skipped"]] == ["aa:aa"],
        str(announcement["skipped"]),
    )
    check(
        "announce gebruikt playlistcontrol cmd:insert",
        ("bb:bb", ["playlistcontrol", "cmd:insert", "track_id:4242"]) in FakeLms.commands,
        str(FakeLms.commands),
    )
    check("announce geeft de titel terug", announcement["title"] == "Omroepbericht", str(announcement["title"]))
    check("announce is standaard niet immediate", announcement["immediate"] is False, str(announcement["immediate"]))
    check(
        "announce slaat zonder immediate niets over",
        not any(ref == "bb:bb" and params[:2] == ["playlist", "index"] for ref, params in FakeLms.commands),
        str(FakeLms.commands),
    )

    # immediate: nummer als volgende zetten én het huidige overslaan.
    FakeLms.state["aa:aa"]["mode"] = "stop"
    FakeLms.state["bb:bb"]["mode"] = "play"
    FakeLms.commands.clear()
    urgent = manager.announce_track(4242, immediate=True)
    check("announce immediate meldt immediate", urgent["immediate"] is True, str(urgent["immediate"]))
    cur = int(FakeLms.state["bb:bb"]["playlist_cur_index"])
    check(
        "announce immediate springt naar de aankondiging",
        FakeLms.queues["bb:bb"][cur] == 4242 and ("bb:bb", ["playlist", "index", cur]) in FakeLms.commands,
        str(FakeLms.commands),
    )
    check("announce immediate markeert de skip", "bb:bb" in manager._expected_skip_until)
    check(
        "announce immediate slaat een stilstaande speler over",
        not any(ref == "aa:aa" and params[:2] == ["playlist", "index"] for ref, params in FakeLms.commands),
        str(FakeLms.commands),
    )

    # De insert kan bij LMS nog niet verwerkt zijn op het moment dat de sprong gaat
    # (twee losse verzoeken). De engine moet daarop wachten en het juiste nummer pakken.
    FakeLms.state["bb:bb"].update({"mode": "play"})
    FakeLms.delay_insert = 2
    FakeLms.commands.clear()
    late = manager.announce_track(5150, immediate=True)
    check("announce immediate wacht op een trage insert", late["immediate"] is True, str(late))
    check("announce immediate meldt geen fout bij trage insert", late["failed"] == [], str(late["failed"]))
    late_cur = int(FakeLms.state["bb:bb"]["playlist_cur_index"])
    check(
        "announce immediate speelt de deurbel ook bij trage insert",
        FakeLms.queues["bb:bb"][late_cur] == 5150,
        str(FakeLms.queues["bb:bb"][:8]),
    )

    try:
        manager.announce_track(999999)
        unknown_rejected = False
    except pe.RequestError as exc:
        unknown_rejected = exc.status == 404
    check("announce weigert een onbekend track_id", unknown_rejected)

    try:
        manager.announce_track("geen-nummer")
        bad_rejected = False
    except pe.RequestError:
        bad_rejected = True
    check("announce weigert een niet-numeriek track_id", bad_rejected)

    # --- Knopgedrag rond "stoppen na dit nummer" -------------------------------
    # Een CastBridge-speler die zijn wachtrij heeft leeggespeeld blijft soms op
    # pause staan. De knop moet dan opnieuw starten, niet hard stoppen.
    def maak_sessie(player_id: str, stop_flag: bool = False) -> None:
        conn = sqlite3.connect(TMP / "test_state.db")
        conn.execute(
            "insert or replace into sessions (player_id, player_name, playlist_name, started_at, "
            "initial_count, topup_count, low_watermark, stop_after_track, active) "
            "values (?, ?, 'DagMix', ?, 8, 4, 2, ?, 1)",
            (player_id, "Laptop", int(time.time()), 1 if stop_flag else 0),
        )
        conn.commit()
        conn.close()

    gestart = []
    origineel_start = manager.start_playlist

    def nep_start(playlist_name, player_name, player_id):
        gestart.append((playlist_name, player_id))

    manager.start_playlist = nep_start
    try:
        # 1) Sessie zonder vlag, speler speelt: stop na dit nummer.
        FakeLms.state["bb:bb"].update({"mode": "play", "time": 40.0})
        maak_sessie("bb:bb")
        FakeLms.commands.clear()
        result = manager.toggle_playlist("DagAvondMix", "Laptop", "bb:bb")
        check("toggle tijdens afspelen zet de stop klaar", result["state"] == "stopping_after_track", str(result))
        check("stop klaarzetten start niets", gestart == [], str(gestart))
        check(
            "stop klaarzetten knipt de wachtrij af",
            any(params[:2] == ["playlist", "delete"] for _ref, params in FakeLms.commands),
            str(FakeLms.commands),
        )
        check("stop klaarzetten zet de vlag", manager.state_store.get_session("bb:bb")["stop_after_track"] == 1)

        # 2) Sessie met vlag: direct afbreken (ook als de speler toevallig stil staat -
        #    de knop gokt niet op mode).
        gestart.clear()
        FakeLms.state["bb:bb"].update({"mode": "pause"})
        FakeLms.commands.clear()
        result = manager.toggle_playlist("DagAvondMix", "Laptop", "bb:bb")
        check("toggle met vlag stopt direct", result["state"] == "stopped", str(result))
        check("harde stop wist de sessie", manager.state_store.get_session("bb:bb") is None)
        check("harde stop start niets", gestart == [], str(gestart))

        # 3) Daarna is er geen sessie meer: de volgende druk start.
        FakeLms.state["bb:bb"].update({"mode": "stop"})
        FakeLms.commands.clear()
        result = manager.toggle_playlist("DagAvondMix", "Laptop", "bb:bb")
        check("toggle zonder sessie start", result["state"] == "playing", str(result))
        check("toggle zonder sessie start de playlist", gestart == [("DagAvondMix", "bb:bb")], str(gestart))

        # 4) Sessie zonder vlag maar er speelt niets: direct afronden, niet starten.
        gestart.clear()
        FakeLms.state["bb:bb"].update({"mode": "stop"})
        maak_sessie("bb:bb")
        result = manager.toggle_playlist("DagAvondMix", "Laptop", "bb:bb")
        check("toggle op een stilstaande sessie rondt af", result["state"] == "stopped", str(result))
        check("stilstaande sessie start niets", gestart == [], str(gestart))
        check("stilstaande sessie wist de sessie", manager.state_store.get_session("bb:bb") is None)
    finally:
        manager.start_playlist = origineel_start

    # De onderhoudslus rondt een wachtende stop af zodra de speler op pause staat.
    FakeLms.state["aa:aa"].update({"mode": "pause", "playlist_tracks": 1, "playlist_cur_index": 0})
    maak_sessie("aa:aa", stop_flag=True)
    FakeLms.commands.clear()
    manager.maintain_sessions()
    check("onderhoudslus rondt stop op pause af", manager.state_store.get_session("aa:aa") is None)
    check("onderhoudslus zet de speler uit", ("aa:aa", ["power", "0"]) in FakeLms.commands, str(FakeLms.commands))
    FakeLms.state["aa:aa"].update({"mode": "stop", "playlist_tracks": 0})

    # Stop na dit nummer: de wachtrij wordt meteen afgeknipt tot het huidige nummer.
    FakeLms.state["bb:bb"].update({"mode": "play", "playlist_cur_index": 1})
    maak_sessie("bb:bb")
    FakeLms.commands.clear()
    stop_result = manager.stop_playlist("Laptop", "bb:bb", "track")
    check("stop na nummer zet de vlag", stop_result["after_current_track"] is True, str(stop_result))
    check(
        "stop na nummer knipt de wachtrij af",
        any(params[:2] == ["playlist", "delete"] for _ref, params in FakeLms.commands),
        str(FakeLms.commands),
    )
    check("stop na nummer onthoudt de index", manager._stop_after_index.get("bb:bb") == 1, str(manager._stop_after_index))

    # LMS schuift door naar de volgende track -> afronden zonder dat er iets blijft spelen.
    FakeLms.state["bb:bb"].update({"playlist_cur_index": 2})
    FakeLms.commands.clear()
    manager.maintain_sessions()
    check("stop na nummer rondt af bij de volgende track", manager.state_store.get_session("bb:bb") is None)
    check(
        "stop na nummer maakt de wachtrij leeg",
        ("bb:bb", ["playlist", "clear"]) in FakeLms.commands,
        str(FakeLms.commands),
    )

    # De timer/waker rondt af als het nummer klaar is.
    FakeLms.state["bb:bb"].update({"mode": "stop", "playlist_cur_index": 4})
    maak_sessie("bb:bb", stop_flag=True)
    manager._stop_after_index["bb:bb"] = 4
    FakeLms.commands.clear()
    manager._stop_after_track_timer("bb:bb")
    check("timer rondt de stop af", manager.state_store.get_session("bb:bb") is None)
    check("timer zet de speler uit", ("bb:bb", ["power", "0"]) in FakeLms.commands, str(FakeLms.commands))

    # De waker rondt af zodra het nummer op zijn einde staat, ook als LMS blijft
    # hangen op mode=play (CastBridge).
    FakeLms.state["bb:bb"].update({"mode": "play", "playlist_cur_index": 4, "time": 199.8, "duration": 200.0})
    maak_sessie("bb:bb", stop_flag=True)
    manager._stop_after_index["bb:bb"] = 4
    FakeLms.commands.clear()
    manager._watch_stop_after_track("bb:bb")
    check("waker rondt af op het einde van het nummer", manager.state_store.get_session("bb:bb") is None)
    check("waker zet de speler uit", ("bb:bb", ["power", "0"]) in FakeLms.commands, str(FakeLms.commands))

    # Een speler die niet (meer) bij LMS bekend is — de telefoon-speler van LyrionJS
    # als de app dicht is, de laptop als hij uit staat — houdt zijn sessie (zodat hij
    # vanzelf weer oppakt), maar mag het log niet elke ronde vullen.
    class _Teller(logging.Handler):
        def __init__(self):
            super().__init__()
            self.meldingen = []

        def emit(self, record):
            self.meldingen.append(record.getMessage())

    onbekend = "cc:cc:telefoon"
    maak_sessie(onbekend)
    teller = _Teller()
    oud_niveau = pe.LOGGER.level
    pe.LOGGER.setLevel(logging.INFO)
    pe.LOGGER.addHandler(teller)
    try:
        manager._unreachable_logged_at.clear()
        teller.meldingen.clear()
        manager.maintain_sessions()
        manager.maintain_sessions()
        manager.maintain_sessions()
    finally:
        pe.LOGGER.removeHandler(teller)
        pe.LOGGER.setLevel(oud_niveau)
    van_onbekend = [melding for melding in teller.meldingen if onbekend in melding]
    check("onbekende speler geeft hooguit één melding", len(van_onbekend) == 1, str(van_onbekend))
    check(
        "onbekende speler houdt zijn sessie",
        manager.state_store.get_session(onbekend) is not None,
    )
    with sqlite3.connect(TMP / "test_state.db") as opruim:
        opruim.execute("delete from sessions where player_id = ?", (onbekend,))

    # De zone-tests hieronder rekenen op hun eigen activiteitstijden; de
    # onderhoudslus heeft tijdens deze tests al het een en ander genoteerd.
    manager._activity_note_at.clear()

    # Speler in `keep_powered_on` blijft aan na een stop (geen power 0).
    import dataclasses

    originele_config = manager.config
    manager.config = dataclasses.replace(originele_config, keep_powered_on=["laptop"])
    FakeLms.state["bb:bb"].update({"mode": "play"})
    maak_sessie("bb:bb", stop_flag=True)
    FakeLms.commands.clear()
    manager.toggle_playlist("DagAvondMix", "Laptop", "bb:bb")
    check(
        "speler in keep_powered_on blijft aan",
        ("bb:bb", ["power", "0"]) not in FakeLms.commands,
        str(FakeLms.commands),
    )
    manager.config = originele_config

    # Hervatten na een onderbreking van buitenaf: zelfde nummer, zelfde positie.
    FakeLms.state["bb:bb"].update({"mode": "stop", "power": 1, "playlist_cur_index": 0})
    maak_sessie("bb:bb")
    manager._suspend_point["bb:bb"] = {"index": 2, "position": 42.0, "at": time.time()}
    FakeLms.commands.clear()
    hervat = manager.resume_suspended("Laptop", "bb:bb")
    check("resume meldt hervat", hervat["resumed"] is True, str(hervat))
    check("resume kiest het juiste nummer", ("bb:bb", ["playlist", "index", 2]) in FakeLms.commands, str(FakeLms.commands))
    check("resume zoekt de positie op", any(ref == "bb:bb" and params[0] == "time" for ref, params in FakeLms.commands), str(FakeLms.commands))
    check("resume start de weergave", ("bb:bb", ["play"]) in FakeLms.commands, str(FakeLms.commands))

    # Niets te hervatten zonder sessie.
    gestart.clear()
    manager.state_store.stop_session("bb:bb")
    try:
        manager.resume_suspended("Laptop", "bb:bb")
        geen_sessie = False
    except pe.RequestError as exc:
        geen_sessie = exc.status == 404
    check("resume zonder sessie geeft 404", geen_sessie)

    # Automatisch hervatten na een onderbreking (mode=stop, wachtrij intact).
    FakeLms.state["bb:bb"].update({"mode": "stop", "power": 1, "playlist_cur_index": 1})
    maak_sessie("bb:bb")
    manager._suspend_point["bb:bb"] = {"index": 1, "position": 33.0, "at": time.time()}
    manager._self_stop_until.pop("bb:bb", None)
    FakeLms.commands.clear()
    manager._auto_resume("bb:bb")
    check("auto-resume hervat", ("bb:bb", ["play"]) in FakeLms.commands, str(FakeLms.commands))

    # Maar niet als de engine zelf net gestopt heeft.
    FakeLms.state["bb:bb"].update({"mode": "stop"})
    maak_sessie("bb:bb")
    manager._self_stop_until["bb:bb"] = time.time() + 60
    FakeLms.commands.clear()
    manager._auto_resume("bb:bb")
    check(
        "auto-resume wacht na een eigen stop",
        ("bb:bb", ["play"]) not in FakeLms.commands,
        str(FakeLms.commands),
    )
    manager._self_stop_until.pop("bb:bb", None)

    # Kantoor gaat spelen, Laptop stopt: nu moet Kantoor gekozen worden.
    FakeLms.state["aa:aa"].update({"mode": "play", "playlist_tracks": 4})
    FakeLms.state["bb:bb"].update({"mode": "stop"})
    manager._note_activity("bb:bb", "Laptop", "play")
    zone = manager.zone_state("Kantoor")
    check("zone volgt de nieuwe speler", zone["player_name"] == "Kantoor", zone["resolved_by"])

    # Niets speelt: laatste activiteit wint (Laptop was net actief).
    FakeLms.state["aa:aa"].update({"mode": "stop"})
    FakeLms.players["aa:aa"]["isplaying"] = 0
    FakeLms.players["bb:bb"]["isplaying"] = 0
    manager._note_activity("aa:aa", "Kantoor", "play")
    time.sleep(1.1)
    manager._note_activity("bb:bb", "Laptop", "pause")
    zone = manager.zone_state("Kantoor")
    check("zonder weergave wint laatst actief", zone["player_name"] == "Laptop", zone["resolved_by"])

    # Expliciete speler wint van de kamerkeuze.
    result = manager.control_player("volume_up", room="Kantoor", player_name="Kantoor")
    check("player_name forceert de speler", result["player_name"] == "Kantoor", result["resolved_by"])

    # Lege wachtrij -> 409 bij next.
    FakeLms.state["aa:aa"]["playlist_tracks"] = 0
    try:
        manager.control_player("next", room="Kantoor", player_name="Kantoor")
        check("next zonder wachtrij faalt", False)
    except pe.RequestError as exc:
        check("next zonder wachtrij faalt", exc.status == 409, str(exc))

    # Stilstaande speler met wachtrij: next zou de weergave starten -> 409.
    FakeLms.state["aa:aa"]["playlist_tracks"] = 3
    try:
        manager.control_player("next", room="Kantoor", player_name="Kantoor")
        check("next op een stilstaande speler faalt", False)
    except pe.RequestError as exc:
        check("next op een stilstaande speler faalt", exc.status == 409, str(exc))
    check("en start de weergave niet", FakeLms.state["aa:aa"]["mode"] == "stop", FakeLms.state["aa:aa"]["mode"])

    # Onbekende kamer en onbekende actie.
    for action, room, code in (("volume_up", "Kelder", 404), ("dansen", "Kantoor", 400)):
        try:
            manager.control_player(action, room=room, player_name="Kantoor")
            check(f"{action}/{room} faalt", False)
        except pe.RequestError as exc:
            check(f"{action}/{room} faalt", exc.status == code, str(exc))

    # Offline: een speler die LMS nooit gezien heeft.
    unnamed = manager.player_state("Onbekend", None)
    check("onbekende speler is offline", unnamed["online"] is False and unnamed["state"] == "offline", str(unnamed["state"]))
    check("offline speler heeft geen volume", unnamed["volume"] is None, str(unnamed["volume"]))

    # Offline: wel bekend, maar de verbinding is weg (laptop uit).
    FakeLms.players["off:01"] = {
        "playerid": "off:01",
        "name": "LaptopOff",
        "modelname": "Squeezelite",
        "connected": 0,
        "power": 0,
        "isplaying": 0,
    }
    FakeLms.state["off:01"] = {"mode": "stop", "power": 0, "mixer volume": 30, "playlist_tracks": 0, "playlist_cur_index": 0, "time": 0}
    disconnected = manager.player_state("LaptopOff", None)
    check(
        "losgekoppelde speler is offline",
        disconnected["online"] is False and disconnected["player_id"] == "off:01",
        str(disconnected),
    )

    # Een kamer waar niemand van verbonden is levert ook een geldige stand.
    leeg = manager.zone_state("Zolder")
    check("lege kamer is offline", leeg["online"] is False and leeg["members"] == [], str(leeg))

    online = manager.player_state("Laptop", None)
    check("verbonden speler is online", online["online"] is True, str(online["online"]))

    print("\nAlle manager-checks geslaagd.")
    check_http(app)
    server.shutdown()
    print("\nAlle checks geslaagd.")
    return 0


def check_http(app) -> None:
    """Controleert de API-laag zoals Homey hem gebruikt."""
    import urllib.error
    import urllib.request

    handler_class = type("TestApiHandler", (pe.PlaylistApiHandler,), {})
    handler_class.engine = app
    api = ThreadingHTTPServer(("127.0.0.1", 0), handler_class)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{api.server_address[1]}"

    def call(path, body=None, token=True):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + path, data=data, method="POST" if body is not None else "GET")
        if body is not None:
            req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("X-API-Key", "x")
        with urllib.request.urlopen(req) as response:
            return response.read().decode("utf-8")

    rooms = json.loads(call("/api/rooms"))
    check("/api/rooms noemt de kamer", rooms["rooms"][0]["name"] == "Kantoor", str(rooms))

    zone = json.loads(call("/api/zone?room=Kantoor"))
    check("/api/zone geeft een speler", bool(zone.get("player_name")), str(zone.get("player_name")))

    payload = json.loads(call("/api/control?token=x", {"action": "volume", "delta": 3, "room": "Kantoor"}))
    check("/api/control via body", payload["ok"] is True, str(payload.get("changed")))

    payload = json.loads(call("/api/control?action=volume_down&room=Kantoor"))
    check("/api/control via query", payload["action"] == "volume_down")

    payload = json.loads(call("/api/state?room=Kantoor"))
    check("/api/state met room", payload["resolved_by"] != "explicit", str(payload["resolved_by"]))
    check("/api/state bevat volume", "volume" in payload and "muted" in payload, str(payload.get("volume")))

    text = call("/api/playing?room=Kantoor")
    check("/api/playing met room", text in {"true", "false"}, text)

    check("/api/online voor verbonden speler", call("/api/online?player_name=Laptop") == "true")
    check("/api/online voor losgekoppelde speler", call("/api/online?player_name=LaptopOff") == "false")
    check("/api/online voor onbekende speler", call("/api/online?player_name=Bestaatniet") == "false")
    check("/api/playing offline is false, geen fout", call("/api/playing?player_name=Bestaatniet") == "false")

    offline_state = json.loads(call("/api/state?player_name=Bestaatniet"))
    check("/api/state offline", offline_state["online"] is False and offline_state["state"] == "offline", str(offline_state))

    empty_zone = json.loads(call("/api/zone?room=Zolder"))
    check("/api/zone zonder leden", empty_zone["online"] is False, str(empty_zone))

    announcement = json.loads(call("/api/announce?track_id=4242"))
    check(
        "/api/announce via query",
        announcement["ok"] is True and announcement["track_id"] == 4242,
        str(announcement),
    )
    urgent = json.loads(call("/api/announce?track_id=4242&immediate=true"))
    check("/api/announce immediate via query", urgent["immediate"] is True, str(urgent.get("immediate")))

    try:
        call("/api/zone?room=Kantoor", token=False)
        check("auth verplicht", False)
    except urllib.error.HTTPError as exc:
        check("auth verplicht", exc.code == 401, str(exc.code))

    api.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
