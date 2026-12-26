#!/usr/bin/env python3
import argparse
import gzip
import http.client
import json
import logging
import re
import sqlite3
import threading
import time
import zlib
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from urllib import error, parse, request


LOGGER = logging.getLogger("playlist-engine")
# Comments are stripped before the SQL is flattened onto a single line. Both
# whole-line comments and trailing ("inline") comments must go: after flattening
# a stray "--" would comment out the rest of the query. The playlist SQL never
# contains "--" inside a string literal.
SQL_COMMENT_RE = re.compile(r"--[^\n]*", re.MULTILINE)
SQL_WHITESPACE_RE = re.compile(r"\s+")


def read_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def resolve_path(base_dir: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return (base_dir / path).resolve()


def flatten_sql(sql_text: str) -> str:
    without_comments = SQL_COMMENT_RE.sub("", sql_text)
    flattened = SQL_WHITESPACE_RE.sub(" ", without_comments).strip()
    return flattened[:-1] if flattened.endswith(";") else flattened


def normalise_genre(value: str) -> str:
    """Genre-naam zoals de playlist-SQL hem vergelijkt: lowercase, geen spaties."""
    return "".join(str(value or "").split()).lower()


def json_response(handler: BaseHTTPRequestHandler, status: int, payload: Dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=True).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def text_response(handler: BaseHTTPRequestHandler, status: int, text: str) -> None:
    raw = text.encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "text/plain; charset=utf-8")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


class RequestError(Exception):
    def __init__(self, message: str, status: int = HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class RoutingWindow:
    playlist: str
    start_minute: int
    end_minute: int
    label: str

    def matches(self, minute_of_day: int) -> bool:
        if self.start_minute == self.end_minute:
            return True
        if self.start_minute < self.end_minute:
            return self.start_minute <= minute_of_day < self.end_minute
        return minute_of_day >= self.start_minute or minute_of_day < self.end_minute


@dataclass(frozen=True)
class PlaylistDefinition:
    identifier: str
    title: str
    sql_path: Path
    enabled: bool
    initial_count: int
    topup_count: int
    low_watermark: int
    description: str
    start_with_genre: str
    artist_repeat_window_tracks: Optional[int] = None
    routing_windows: List[RoutingWindow] = field(default_factory=list)

    def to_api_payload(self) -> Dict[str, Any]:
        return {
            "id": self.identifier,
            "title": self.title,
            "sql_file": self.sql_path.name,
            "enabled": self.enabled,
            "initial_count": self.initial_count,
            "topup_count": self.topup_count,
            "low_watermark": self.low_watermark,
            "description": self.description,
            "start_with_genre": self.start_with_genre,
            "artist_repeat_window_tracks": self.artist_repeat_window_tracks,
            "routing_targets": [window.playlist for window in self.routing_windows],
        }


@dataclass(frozen=True)
class RoomDefinition:
    """Een kamer met één of meer LMS-spelers (bijv. een Cast-box en een laptop).

    De volgorde in `players` is de voorkeursvolgorde; `default_player` is de
    terugval als er nog nooit iets op een van de spelers speelde.
    """

    name: str
    players: List[str]
    default_player: Optional[str] = None
    volume_step: int = 5

    def to_api_payload(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "players": list(self.players),
            "default_player": self.default_player,
            "volume_step": self.volume_step,
        }


@dataclass
class EngineConfig:
    config_path: Path
    listen_host: str
    listen_port: int
    api_token: str
    lms_base_url: str
    library_db: Path
    persist_db: Path
    playlists_dir: Path
    state_db: Path
    poll_interval_seconds: int
    default_initial_count: int
    default_topup_count: int
    default_low_watermark: int
    candidate_multiplier: int
    history_reset_on_exhaustion: bool
    artist_repeat_window_tracks: int
    player_recovery_enabled: bool
    player_recovery_grace_seconds: int
    player_recovery_cooldown_seconds: int
    receiver_reset_after_idle_seconds: int
    stalled_playback_detection_enabled: bool
    stalled_playback_grace_seconds: int
    stalled_playback_start_grace_seconds: int
    stalled_playback_progress_tolerance_seconds: float
    queue_pruning_enabled: bool
    queue_prune_keep_played_tracks: int
    queue_prune_min_tracks: int
    auto_discover_playlists: bool
    skip_rules: List[Dict[str, Any]]
    playlists: Dict[str, PlaylistDefinition]
    rooms: Dict[str, RoomDefinition] = field(default_factory=dict)
    # Per genre (lowercase, zonder spaties) een regel voor de selectie, zie
    # _parse_genre_rules. Wordt gebruikt voor genres die binnen een sessie
    # opnieuw langs mogen komen, zoals Nieuwjaar (max 1 per uur).
    genre_rules: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Spelers die na een stop aan mogen blijven (geen `power 0`). Voor een
    # Cast-speaker zonder scherm scheelt dat een nieuwe LAUNCH van de receiver -
    # en dus het opstartgeluidje van het apparaat. Namen (case-insensitive).
    keep_powered_on: List[str] = field(default_factory=list)
    # 0 = uit. Groter dan 0: hervat een sessie die van buitenaf gestopt is na
    # zoveel seconden op dezelfde positie (zie _schedule_auto_resume).
    auto_resume_after_suspend_seconds: int = 0

    @classmethod
    def load(cls, config_path: Path) -> "EngineConfig":
        raw = read_json(config_path)
        base_dir = config_path.parent.resolve()

        api = raw.get("api", {})
        lms = raw.get("lms", {})
        engine = raw.get("engine", {})

        playlists_dir = resolve_path(base_dir, engine.get("playlists_dir", "."))
        default_initial_count = int(engine.get("default_initial_count", 20))
        default_topup_count = int(engine.get("default_topup_count", 10))
        default_low_watermark = int(engine.get("default_low_watermark", 5))
        stalled_playback_detection_enabled = bool(engine.get("stalled_playback_detection_enabled", True))
        stalled_playback_grace_seconds = max(15, int(engine.get("stalled_playback_grace_seconds", 45)))
        stalled_playback_start_grace_seconds = max(
            10, int(engine.get("stalled_playback_start_grace_seconds", 20))
        )
        receiver_reset_after_idle_seconds = max(
            0, int(engine.get("receiver_reset_after_idle_seconds", 1800))
        )
        stalled_playback_progress_tolerance_seconds = max(
            0.0,
            float(engine.get("stalled_playback_progress_tolerance_seconds", 2.5)),
        )
        queue_pruning_enabled = bool(engine.get("queue_pruning_enabled", True))
        queue_prune_keep_played_tracks = max(0, int(engine.get("queue_prune_keep_played_tracks", 2)))
        queue_prune_min_tracks = max(1, int(engine.get("queue_prune_min_tracks", 10)))
        playlist_overrides = dict(raw.get("playlist_overrides", {}))
        configured_playlists = dict(raw.get("playlists", {}))
        auto_discover_playlists = bool(engine.get("auto_discover_playlists", True))
        rooms = cls._parse_rooms(raw.get("rooms", {}))

        playlist_catalog: Dict[str, PlaylistDefinition] = {}

        for playlist_id, playlist_config in configured_playlists.items():
            merged_config = dict(playlist_config)
            merged_config.update(playlist_overrides.get(playlist_id, {}))
            sql_file = merged_config.get("sql_file", f"{playlist_id}.sql")
            sql_path = resolve_path(playlists_dir, sql_file)
            routing_windows = cls._parse_routing_windows(merged_config.get("routing_windows", []), playlist_id)
            playlist_catalog[playlist_id] = PlaylistDefinition(
                identifier=playlist_id,
                title=str(merged_config.get("title", playlist_id)),
                sql_path=sql_path,
                enabled=bool(merged_config.get("enabled", True)),
                initial_count=int(merged_config.get("initial_count", default_initial_count)),
                topup_count=int(merged_config.get("topup_count", default_topup_count)),
                low_watermark=int(merged_config.get("low_watermark", default_low_watermark)),
                description=str(merged_config.get("description", "")).strip(),
                start_with_genre=str(merged_config.get("start_with_genre", "")).strip(),
                artist_repeat_window_tracks=cls._parse_optional_int(
                    merged_config.get("artist_repeat_window_tracks")
                ),
                routing_windows=routing_windows,
            )

        if auto_discover_playlists and playlists_dir.exists():
            for sql_path in sorted(playlists_dir.glob("*.sql")):
                playlist_id = sql_path.stem
                if playlist_id in playlist_catalog:
                    continue
                merged_config = dict(playlist_overrides.get(playlist_id, {}))
                routing_windows = cls._parse_routing_windows(merged_config.get("routing_windows", []), playlist_id)
                playlist_catalog[playlist_id] = PlaylistDefinition(
                    identifier=playlist_id,
                    title=str(merged_config.get("title", playlist_id)),
                    sql_path=sql_path,
                    enabled=bool(merged_config.get("enabled", True)),
                    initial_count=int(merged_config.get("initial_count", default_initial_count)),
                    topup_count=int(merged_config.get("topup_count", default_topup_count)),
                    low_watermark=int(merged_config.get("low_watermark", default_low_watermark)),
                    description=str(merged_config.get("description", "")).strip(),
                    start_with_genre=str(merged_config.get("start_with_genre", "")).strip(),
                    artist_repeat_window_tracks=cls._parse_optional_int(
                        merged_config.get("artist_repeat_window_tracks")
                    ),
                    routing_windows=routing_windows,
                )

        return cls(
            config_path=config_path.resolve(),
            listen_host=api.get("host", "0.0.0.0"),
            listen_port=int(api.get("port", 8787)),
            api_token=api.get("token", ""),
            lms_base_url=lms.get("base_url", "http://127.0.0.1:9000").rstrip("/"),
            library_db=resolve_path(base_dir, lms.get("library_db", "library.db")),
            persist_db=resolve_path(base_dir, lms.get("persist_db", "persist.db")),
            playlists_dir=playlists_dir,
            state_db=resolve_path(base_dir, engine.get("state_db", "playlist_engine_state.db")),
            poll_interval_seconds=int(engine.get("poll_interval_seconds", 10)),
            default_initial_count=default_initial_count,
            default_topup_count=default_topup_count,
            default_low_watermark=default_low_watermark,
            candidate_multiplier=int(engine.get("candidate_multiplier", 4)),
            history_reset_on_exhaustion=bool(engine.get("history_reset_on_exhaustion", True)),
            artist_repeat_window_tracks=max(0, int(engine.get("artist_repeat_window_tracks", 30))),
            player_recovery_enabled=bool(engine.get("player_recovery_enabled", True)),
            player_recovery_grace_seconds=max(5, int(engine.get("player_recovery_grace_seconds", 45))),
            player_recovery_cooldown_seconds=max(10, int(engine.get("player_recovery_cooldown_seconds", 120))),
            receiver_reset_after_idle_seconds=receiver_reset_after_idle_seconds,
            stalled_playback_detection_enabled=stalled_playback_detection_enabled,
            stalled_playback_grace_seconds=stalled_playback_grace_seconds,
            stalled_playback_start_grace_seconds=stalled_playback_start_grace_seconds,
            stalled_playback_progress_tolerance_seconds=stalled_playback_progress_tolerance_seconds,
            queue_pruning_enabled=queue_pruning_enabled,
            queue_prune_keep_played_tracks=queue_prune_keep_played_tracks,
            queue_prune_min_tracks=queue_prune_min_tracks,
            auto_discover_playlists=auto_discover_playlists,
            skip_rules=list(raw.get("skip_rules", [])),
            playlists=playlist_catalog,
            rooms=rooms,
            genre_rules=cls._parse_genre_rules(raw.get("genre_rules", {})),
            keep_powered_on=[
                str(name).strip().lower() for name in raw.get("keep_powered_on", []) if str(name).strip()
            ],
            auto_resume_after_suspend_seconds=max(0, int(engine.get("auto_resume_after_suspend_seconds", 0))),
        )

    def room_definition(self, name: str) -> Optional[RoomDefinition]:
        lowered = str(name or "").strip().lower()
        if not lowered:
            return None
        for room in self.rooms.values():
            if room.name.lower() == lowered:
                return room
        return None

    def room_payloads(self) -> List[Dict[str, Any]]:
        return [room.to_api_payload() for room in sorted(self.rooms.values(), key=lambda item: item.name.lower())]

    @classmethod
    def _parse_rooms(cls, raw_rooms: Any) -> Dict[str, RoomDefinition]:
        """Leest het `rooms`-blok.

        Beide vormen zijn toegestaan:
            "rooms": {"Kantoor": ["Kantoor", "Laptop"]}
            "rooms": {"Kantoor": {"players": ["Kantoor", "Laptop"],
                                    "default": "Kantoor", "volume_step": 5}}
        """
        rooms: Dict[str, RoomDefinition] = {}
        if not isinstance(raw_rooms, dict):
            return rooms

        for room_name, raw_room in raw_rooms.items():
            name = str(room_name or "").strip()
            if not name:
                continue
            if isinstance(raw_room, dict):
                players = [str(item).strip() for item in raw_room.get("players", []) if str(item).strip()]
                default_player = str(raw_room.get("default") or "").strip() or (players[0] if players else None)
                try:
                    volume_step = max(1, min(50, int(raw_room.get("volume_step", 5))))
                except (TypeError, ValueError):
                    volume_step = 5
            else:
                players = [str(item).strip() for item in (raw_room or []) if str(item).strip()]
                default_player = players[0] if players else None
                volume_step = 5
            rooms[name] = RoomDefinition(
                name=name,
                players=players,
                default_player=default_player,
                volume_step=volume_step,
            )
        return rooms

    @staticmethod
    def _parse_optional_int(value: Any) -> Optional[int]:
        if value is None:
            return None
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return None

    @classmethod
    def _parse_genre_rules(cls, raw_rules: Any) -> Dict[str, Dict[str, Any]]:
        """Leest het `genre_rules`-blok.

        Voorbeeld:
            "genre_rules": {
                "NewYear": {"exempt_from_history": true, "max_in_queue": 1}
            }

        - exempt_from_history (default true): het nummer mag binnen dezelfde
          sessie opnieuw gekozen worden. Zonder dit speelt een klein genre als
          NewYear elk nummer maar één keer per sessie, ook al staat er in de
          SQL een uurlijkse rotatie.
        - max_in_queue (default 0 = onbeperkt): hoeveel nummers met dit genre
          er tegelijk in de wachtrij mogen staan. Zo komen twee Nieuwjaars-
          nummers nooit achter elkaar.
        - exempt_from_min_rating (default false): dit genre mag de
          `min_rating_stars`-regel negeren. Nodig voor Sinterklaas: de SQL
          staat die nummers op 5 december toe ook al zijn ze onbeoordeeld,
          maar de ratingregel van de engine gooide ze daarna alsnog weg.
        - exempt_from_tempo_rules (default false): dit genre mag ook de
          tempo-regel van de avondmix negeren (geen fast/very fast, en geen
          BPM >= 135 zonder TEMPO-tag). Op sinterklaasavond moeten die
          nummers gewoon mee kunnen doen.
        """
        rules: Dict[str, Dict[str, Any]] = {}
        if not isinstance(raw_rules, dict):
            return rules

        for genre_name, raw_rule in raw_rules.items():
            key = normalise_genre(str(genre_name))
            if not key:
                continue
            if isinstance(raw_rule, dict):
                exempt = bool(raw_rule.get("exempt_from_history", True))
                max_in_queue = cls._parse_optional_int(raw_rule.get("max_in_queue")) or 0
                exempt_rating = bool(raw_rule.get("exempt_from_min_rating", False))
                exempt_tempo = bool(raw_rule.get("exempt_from_tempo_rules", False))
            else:
                # Korte vorm: alleen een boolean of een getal.
                exempt = bool(raw_rule) if isinstance(raw_rule, bool) else True
                max_in_queue = 0 if isinstance(raw_rule, bool) else (cls._parse_optional_int(raw_rule) or 0)
                exempt_rating = False
                exempt_tempo = False
            rules[key] = {
                "exempt_from_history": exempt,
                "max_in_queue": max_in_queue,
                "exempt_from_min_rating": exempt_rating,
                "exempt_from_tempo_rules": exempt_tempo,
            }
        return rules

    @staticmethod
    def _parse_clock_minutes(value: str) -> int:
        match = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value).strip())
        if not match:
            raise ValueError(f"Invalid routing time value: {value}")
        hour = int(match.group(1))
        minute = int(match.group(2))
        if hour not in range(24) or minute not in range(60):
            raise ValueError(f"Invalid routing time value: {value}")
        return hour * 60 + minute

    @classmethod
    def _parse_routing_windows(cls, raw_windows: Any, playlist_id: str) -> List[RoutingWindow]:
        windows: List[RoutingWindow] = []
        for index, raw_window in enumerate(raw_windows or []):
            if not isinstance(raw_window, dict):
                raise ValueError(f"Invalid routing window for {playlist_id}: {raw_window}")
            target = str(raw_window.get("playlist", "")).strip()
            start = str(raw_window.get("start", "")).strip()
            end = str(raw_window.get("end", "")).strip()
            if not target or not start or not end:
                raise ValueError(f"Incomplete routing window {index + 1} for {playlist_id}")
            windows.append(
                RoutingWindow(
                    playlist=target,
                    start_minute=cls._parse_clock_minutes(start),
                    end_minute=cls._parse_clock_minutes(end),
                    label=f"{start}-{end}",
                )
            )
        return windows

    def playlist_definition(self, playlist_name: str) -> PlaylistDefinition:
        playlist = self.playlists.get(playlist_name)
        if not playlist or not playlist.enabled:
            raise RequestError(f"Playlist not found or disabled: {playlist_name}", HTTPStatus.NOT_FOUND)
        if not playlist.sql_path.exists():
            raise RequestError(f"Playlist SQL not found: {playlist.sql_path}", HTTPStatus.NOT_FOUND)
        return playlist

    def resolve_playlist_definition(self, playlist_name: str) -> PlaylistDefinition:
        current_time = time.localtime()
        return self._resolve_playlist_definition(playlist_name, current_time, set())

    def _resolve_playlist_definition(
        self,
        playlist_name: str,
        current_time: time.struct_time,
        visited: set,
    ) -> PlaylistDefinition:
        if playlist_name in visited:
            raise RequestError(f"Playlist routing loop detected for {playlist_name}", HTTPStatus.INTERNAL_SERVER_ERROR)
        visited.add(playlist_name)

        playlist = self.playlist_definition(playlist_name)
        if not playlist.routing_windows:
            return playlist

        minute_of_day = current_time.tm_hour * 60 + current_time.tm_min
        for window in playlist.routing_windows:
            if window.matches(minute_of_day):
                return self._resolve_playlist_definition(window.playlist, current_time, visited)

        return playlist

    def playlist_payloads(self) -> List[Dict[str, Any]]:
        return [
            playlist.to_api_payload()
            for playlist in sorted(self.playlists.values(), key=lambda item: item.title.lower())
            if playlist.enabled
        ]


class StateStore:
    def __init__(self, state_db: Path):
        self.state_db = state_db
        self.state_db.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.state_db)
        connection.row_factory = sqlite3.Row
        return connection

    def _init_db(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                create table if not exists sessions (
                    player_id text primary key,
                    player_name text not null,
                    playlist_name text not null,
                    started_at integer not null,
                    initial_count integer not null,
                    topup_count integer not null,
                    low_watermark integer not null,
                    active integer not null default 1
                );

                create table if not exists history (
                    player_id text not null,
                    playlist_name text not null,
                    track_id integer not null,
                    queued_at integer not null,
                    primary key (player_id, playlist_name, track_id)
                );

                create table if not exists player_activity (
                    player_id text primary key,
                    player_name text,
                    last_active_at integer not null,
                    last_mode text
                );
                """
            )

            # Migratie: vlag voor "stop na het huidige nummer".
            kolommen = {rij[1] for rij in connection.execute("pragma table_info(sessions)")}
            if "stop_after_track" not in kolommen:
                connection.execute(
                    "alter table sessions add column stop_after_track integer not null default 0"
                )

    def save_session(self, player_id: str, player_name: str, playlist_name: str, playlist: PlaylistDefinition) -> None:
        now = int(time.time())
        with self._connect() as connection:
            connection.execute("delete from history where player_id = ?", (player_id,))
            connection.execute(
                """
                insert into sessions (
                    player_id, player_name, playlist_name, started_at, initial_count, topup_count, low_watermark, active
                ) values (?, ?, ?, ?, ?, ?, ?, 1)
                on conflict(player_id) do update set
                    player_name = excluded.player_name,
                    playlist_name = excluded.playlist_name,
                    started_at = excluded.started_at,
                    initial_count = excluded.initial_count,
                    topup_count = excluded.topup_count,
                    low_watermark = excluded.low_watermark,
                    stop_after_track = 0,
                    active = 1
                """,
                (
                    player_id,
                    player_name,
                    playlist_name,
                    now,
                    playlist.initial_count,
                    playlist.topup_count,
                    playlist.low_watermark,
                ),
            )

    def stop_session(self, player_id: str) -> None:
        with self._connect() as connection:
            connection.execute("delete from sessions where player_id = ?", (player_id,))
            connection.execute("delete from history where player_id = ?", (player_id,))

    def get_session(self, player_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as connection:
            row = connection.execute(
                "select player_id, player_name, playlist_name, started_at, initial_count, topup_count, "
                "low_watermark, stop_after_track from sessions where player_id = ? and active = 1",
                (player_id,),
            ).fetchone()
        return dict(row) if row else None

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "select player_id, player_name, playlist_name, started_at, initial_count, topup_count, low_watermark, stop_after_track from sessions where active = 1 order by player_name collate nocase"
            ).fetchall()
        return [dict(row) for row in rows]

    def set_stop_after_track(self, player_id: str, value: bool) -> None:
        with self._connect() as connection:
            connection.execute(
                "update sessions set stop_after_track = ? where player_id = ?",
                (1 if value else 0, player_id),
            )

    def add_history(self, player_id: str, playlist_name: str, track_ids: Sequence[int]) -> None:
        now = int(time.time())
        with self._connect() as connection:
            connection.executemany(
                "insert or ignore into history (player_id, playlist_name, track_id, queued_at) values (?, ?, ?, ?)",
                [(player_id, playlist_name, int(track_id), now) for track_id in track_ids],
            )

    def history_for_player(self, player_id: str, playlist_name: str) -> List[int]:
        with self._connect() as connection:
            rows = connection.execute(
                "select track_id from history where player_id = ? and playlist_name = ? order by queued_at asc",
                (player_id, playlist_name),
            ).fetchall()
        return [int(row[0]) for row in rows]

    def clear_history(self, player_id: str, playlist_name: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "delete from history where player_id = ? and playlist_name = ?",
                (player_id, playlist_name),
            )

    def note_player_activity(self, player_id: str, player_name: str, mode: str) -> None:
        """Onthoudt wanneer een speler voor het laatst speelde of pauzeerde.

        Wordt gebruikt om binnen een kamer met meerdere spelers de "laatst
        actieve" te kiezen. Overleeft een herstart van de engine.
        """
        with self._connect() as connection:
            connection.execute(
                """
                insert into player_activity (player_id, player_name, last_active_at, last_mode)
                values (?, ?, ?, ?)
                on conflict(player_id) do update set
                    player_name = excluded.player_name,
                    last_active_at = excluded.last_active_at,
                    last_mode = excluded.last_mode
                """,
                (player_id, player_name or "", int(time.time()), str(mode or "")),
            )

    def player_activity(self, player_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as connection:
            row = connection.execute(
                "select player_id, player_name, last_active_at, last_mode from player_activity where player_id = ?",
                (player_id,),
            ).fetchone()
        return dict(row) if row else None


class LmsClient:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def _request(self, player_ref: str, params: List[Any]) -> Dict[str, Any]:
        payload = {
            "id": 1,
            "method": "slim.request",
            "params": [player_ref, params],
        }
        body = json.dumps(payload).encode("utf-8")
        req = request.Request(
            url=f"{self.base_url}/jsonrpc.js",
            data=body,
            headers={
                "Content-Type": "application/json",
                # Ask LMS explicitly for an uncompressed body. Some responses are
                # otherwise gzip encoded, which used to break the JSON decode and
                # abort an entire maintenance pass for every player.
                "Accept-Encoding": "identity",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=60) as response:
                raw = response.read()
                content_encoding = str(response.headers.get("Content-Encoding", "")).lower()
        except (error.URLError, OSError, http.client.HTTPException) as exc:
            # OSError covers ConnectionReset/RemoteDisconnected, HTTPException
            # covers malformed responses. Without this a single hiccup aborts
            # the whole maintenance pass and all later players are skipped.
            raise RequestError(f"LMS request failed: {exc}", HTTPStatus.BAD_GATEWAY) from exc

        # Defensive fallback: decompress anyway if LMS ignored the request above.
        if raw[:2] == b"\x1f\x8b" or "gzip" in content_encoding:
            try:
                raw = gzip.decompress(raw)
            except (OSError, EOFError, zlib.error) as exc:
                raise RequestError(
                    f"LMS returned unreadable gzip data: {exc}",
                    HTTPStatus.BAD_GATEWAY,
                ) from exc

        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            # Surface bad payloads as a normal LMS failure instead of an
            # unhandled exception, so one player cannot stall all others.
            raise RequestError(
                f"LMS returned an unreadable response: {exc}",
                HTTPStatus.BAD_GATEWAY,
            ) from exc

    def list_players(self) -> List[Dict[str, Any]]:
        response = self._request("", ["players", 0, 100])
        payload = response.get("result") if isinstance(response, dict) else None
        if not isinstance(payload, dict):
            raise RequestError("LMS returned no usable player list", HTTPStatus.BAD_GATEWAY)
        return list(payload.get("players_loop", []))

    def find_player(
        self,
        player_name: Optional[str],
        player_id: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        """Zoekt een speler zonder fout te gooien (None = niet bij LMS bekend).

        Een speler die niet verbonden is (laptop uit, Cast-apparaat losgekoppeld)
        staat niet in de spelerslijst. Voor Homey is dat een geldige stand en
        geen fout, dus deze variant bestaat naast `resolve_player`.
        """
        players = self.list_players()

        if player_id:
            exact = [player for player in players if player.get("playerid") == player_id]
            if exact:
                return exact[0]

        if player_name:
            exact = [player for player in players if player.get("name") == player_name]
            if len(exact) == 1:
                return exact[0]

            partial = [player for player in players if player_name.lower() in str(player.get("name") or "").lower()]
            if len(partial) == 1:
                return partial[0]

        return None

    def resolve_player(self, player_name: Optional[str], player_id: Optional[str]) -> Dict[str, Any]:
        player = self.find_player(player_name, player_id)
        if player is None:
            raise RequestError("Could not resolve LMS player.", HTTPStatus.NOT_FOUND)
        return player

    def status(self, player_id: str) -> Dict[str, Any]:
        response = self._request(player_id, ["status", 0, 500, "tags:cgABbehldiqtyrSSuoKLNJ"])
        # LMS answers an unknown or reconnecting player with "result": [] instead of
        # an object. Treat that as a transient LMS failure (like any other bad
        # response) so that one player can never abort the whole maintenance pass.
        payload = response.get("result") if isinstance(response, dict) else None
        if not isinstance(payload, dict):
            raise RequestError(
                f"LMS returned no usable status for {player_id}",
                HTTPStatus.BAD_GATEWAY,
            )
        return dict(payload)

    def status_brief(self, player_id: str) -> Dict[str, Any]:
        """Lichte status (zonder wachtrij): mode, tijd, duratie en queue-index.

        Wordt gebruikt door de waker van "stop na dit nummer", die een paar keer
        per seconde kijkt of het nummer al klaar is. Een volledige status met 500
        wachtrijregels zou daarvoor te veel werk zijn.
        """
        response = self._request(player_id, ["status", 0, 0])
        payload = response.get("result") if isinstance(response, dict) else None
        return dict(payload) if isinstance(payload, dict) else {}

    def power_on(self, player_id: str) -> None:
        self._request(player_id, ["power", 1])

    def play_track(self, player_id: str, track_id: int) -> None:
        self._request(player_id, ["playlist", "playtracks", f"track.id={track_id}"])

    def add_track(self, player_id: str, track_id: int) -> None:
        self._request(player_id, ["playlist", "addtracks", f"track.id={track_id}"])

    def add_tracks(self, player_id: str, track_ids: Sequence[int]) -> None:
        """Voeg meerdere tracks in één LMS-verzoek toe."""
        ids = [int(track_id) for track_id in track_ids]
        if not ids:
            return
        if len(ids) == 1:
            self.add_track(player_id, ids[0])
            return
        self._request(player_id, ["playlistcontrol", "cmd:add", "track_id:" + ",".join(str(i) for i in ids)])

    def insert_track(self, player_id: str, track_id: int) -> None:
        """Zet één track direct ná het huidige nummer (LMS: cmd:insert)."""
        self._request(player_id, ["playlistcontrol", "cmd:insert", f"track_id:{int(track_id)}"])

    def play_index(self, player_id: str, index: int) -> None:
        self._request(player_id, ["playlist", "index", max(0, int(index))])

    def seek(self, player_id: str, seconds: float) -> None:
        """Spring naar een positie in het huidige nummer (LMS: time)."""
        self._request(player_id, ["time", round(max(0.0, float(seconds)), 1)])

    def delete_track_at_index(self, player_id: str, index: int) -> None:
        self._request(player_id, ["playlist", "delete", max(0, int(index))])

    def play(self, player_id: str) -> None:
        self._request(player_id, ["play"])

    def pause(self, player_id: str) -> None:
        self._request(player_id, ["pause", "1"])

    def resume(self, player_id: str) -> None:
        self._request(player_id, ["pause", "0"])

    def next_track(self, player_id: str) -> None:
        self._request(player_id, ["playlist", "index", "+1"])

    def previous_track(self, player_id: str) -> None:
        self._request(player_id, ["playlist", "index", "-1"])

    def set_volume(self, player_id: str, value: int) -> None:
        self._request(player_id, ["mixer", "volume", str(max(0, min(100, int(value))))])

    def change_volume(self, player_id: str, delta: int) -> None:
        delta = int(delta)
        if delta == 0:
            return
        self._request(player_id, ["mixer", "volume", f"{delta:+d}"])

    def set_muting(self, player_id: str, value: Any) -> None:
        """0 = unmute, 1 = mute, "toggle" = wisselen."""
        if isinstance(value, str):
            self._request(player_id, ["mixer", "muting", value])
            return
        self._request(player_id, ["mixer", "muting", "1" if value else "0"])

    def stop(self, player_id: str) -> None:
        self._request(player_id, ["stop"])

    def clear_queue(self, player_id: str) -> None:
        self._request(player_id, ["playlist", "clear"])

    def power_off(self, player_id: str) -> None:
        self._request(player_id, ["power", "0"])


class TrackSelector:
    def __init__(self, config: EngineConfig, state_store: StateStore):
        self.config = config
        self.state_store = state_store

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.config.library_db)
        connection.row_factory = sqlite3.Row
        connection.execute("attach database ? as persist", (str(self.config.persist_db),))
        return connection

    def track_title(self, track_id: int) -> Optional[str]:
        """Titel van één track, of None als het id niet (meer) bestaat."""
        try:
            wanted = int(track_id)
        except (TypeError, ValueError):
            return None
        with self._connect() as connection:
            row = connection.execute(
                "select title from tracks where id = ? and audio = 1", (wanted,)
            ).fetchone()
        if row is None or row[0] is None:
            return None
        return str(row[0]).strip() or None

    def _prepare_sql(self, sql_text: str, player_id: str, limit: int) -> str:
        prepared = flatten_sql(sql_text)
        prepared = prepared.replace("'PlaylistPlayer'", f"'{player_id}'")
        prepared = prepared.replace("'PlaylistLimit'", str(limit))
        prepared = prepared.replace("PlaylistLimit", str(limit))
        prepared = prepared.replace("'PlaylistOffset'", "0")
        prepared = prepared.replace("PlaylistOffset", "0")
        prepared = prepared.replace("'PlaylistTrackMinDuration'", "90")
        prepared = prepared.replace("PlaylistTrackMinDuration", "90")
        if re.search(r"\blimit\b", prepared, re.IGNORECASE):
            return prepared
        return f"{prepared} limit {limit}"

    def _fetch_metadata(self, connection: sqlite3.Connection, track_ids: Sequence[int]) -> Dict[int, Dict[str, Any]]:
        if not track_ids:
            return {}

        placeholders = ",".join("?" for _ in track_ids)
        rows = connection.execute(
            f"""
            select
                t.id,
                t.title,
                t.url,
                t.secs,
                coalesce(t.bpm, 0) as bpm,
                t.primary_artist as primary_artist_id,
                coalesce(pa.name, '') as primary_artist_name,
                coalesce(tp.rating, 0) as rating,
                max(case when lower(ctta.attr) = 'tempo' then 1 else 0 end) as tempo_has_tag,
                max(case when lower(ctta.attr) = 'tempo' and lower(trim(ctta.value)) = 'fast' then 1 else 0 end) as tempo_is_fast,
                max(case when lower(ctta.attr) = 'tempo' and lower(trim(ctta.value)) = 'very fast' then 1 else 0 end) as tempo_is_very_fast,
                group_concat(distinct g.name) as genres,
                group_concat(distinct ct.contributor) as contributor_ids,
                group_concat(distinct ca.name) as contributor_names
            from tracks t
            left join persist.tracks_persistent tp on tp.urlmd5 = t.urlmd5
            left join contributors pa on pa.id = t.primary_artist
            left join genre_track gt on gt.track = t.id
            left join genres g on g.id = gt.genre
            left join contributor_track ct on ct.track = t.id
            left join contributors ca on ca.id = ct.contributor
            left join customtagimporter_track_attributes ctta on ctta.track = t.id
            where t.id in ({placeholders})
            group by t.id, t.title, t.url, t.secs, t.bpm, t.primary_artist, pa.name, tp.rating
            """,
            [int(track_id) for track_id in track_ids],
        ).fetchall()

        metadata: Dict[int, Dict[str, Any]] = {}
        for row in rows:
            genres: List[str] = []
            if row["genres"]:
                genres = [genre.strip() for genre in str(row["genres"]).split(",") if genre.strip()]
            artist_ids: List[int] = []
            artist_names: List[str] = []
            seen_artist_ids = set()
            seen_artist_names = set()

            primary_artist_id = row["primary_artist_id"]
            if primary_artist_id is not None:
                primary_artist_id_int = int(primary_artist_id)
                artist_ids.append(primary_artist_id_int)
                seen_artist_ids.add(primary_artist_id_int)
            primary_artist_name = str(row["primary_artist_name"] or "").strip()
            if primary_artist_name:
                artist_names.append(primary_artist_name)
                seen_artist_names.add(primary_artist_name.lower())

            if row["contributor_ids"]:
                for value in str(row["contributor_ids"]).split(","):
                    value = value.strip()
                    if not value:
                        continue
                    contributor_id = int(value)
                    if contributor_id in seen_artist_ids:
                        continue
                    artist_ids.append(contributor_id)
                    seen_artist_ids.add(contributor_id)

            if row["contributor_names"]:
                for value in str(row["contributor_names"]).split(","):
                    name = value.strip()
                    if not name:
                        continue
                    lowered = name.lower()
                    if lowered in seen_artist_names:
                        continue
                    artist_names.append(name)
                    seen_artist_names.add(lowered)

            metadata[int(row["id"])] = {
                "id": int(row["id"]),
                "title": row["title"],
                "url": row["url"],
                "secs": row["secs"],
                "bpm": int(row["bpm"] or 0),
                "rating": int(row["rating"] or 0),
                "tempo_has_tag": bool(int(row["tempo_has_tag"] or 0)),
                "tempo_is_fast": bool(int(row["tempo_is_fast"] or 0)),
                "tempo_is_very_fast": bool(int(row["tempo_is_very_fast"] or 0)),
                "genres": genres,
                "artist_ids": artist_ids,
                "artists": artist_names,
            }
        return metadata

    def _passes_skip_rules(self, track: Dict[str, Any]) -> bool:
        for rule in self.config.skip_rules:
            if not rule.get("enabled", True):
                continue

            kind = rule.get("kind")
            if kind == "exclude_genre":
                blocked = str(rule.get("value", "")).strip().lower()
                # Genre Hits wint van elke genre-uitsluiting, net als in de
                # playlist-SQL: een nummer dat als hit getagd is mag altijd mee.
                if (
                    blocked
                    and not self._has_genre(track, "Hits")
                    and any(blocked == genre.lower() for genre in track.get("genres", []))
                ):
                    return False

            if kind == "min_rating_stars":
                # Sommige genres zijn uitgezonderd van de ratingvloer (bijv.
                # Sinterklaas: alle 19 nummers zijn onbeoordeeld). De SQL
                # bepaalt zelf wanneer zo'n genre mag meedoen.
                if self._genre_rule_flag(track, "exempt_from_min_rating"):
                    continue
                minimum_stars = float(rule.get("value", 0))
                minimum_rating = int(minimum_stars * 20)
                rating = int(track.get("rating", 0) or 0)
                if minimum_rating > 0 and rating <= 0:
                    return False
                if rating < minimum_rating:
                    return False

        return True

    def _passes_playlist_tempo_rules(self, resolved_playlist_id: str, track: Dict[str, Any]) -> bool:
        # Sommige genres (bijv. Sinterklaas op 5 december) mogen de tempo-regel
        # van de avondmix negeren; de SQL bepaalt wanneer ze Ã¼berhaupt mogen.
        if self._genre_rule_flag(track, "exempt_from_tempo_rules"):
            return True

        tempo_has_tag = bool(track.get("tempo_has_tag", False))
        tempo_is_fast = bool(track.get("tempo_is_fast", False))
        tempo_is_very_fast = bool(track.get("tempo_is_very_fast", False))
        bpm = int(track.get("bpm", 0) or 0)

        if resolved_playlist_id == "DagMix" and tempo_is_very_fast:
            return False

        if resolved_playlist_id == "AvondMix":
            if tempo_is_fast or tempo_is_very_fast:
                return False
            if not tempo_has_tag and bpm >= 135:
                return False

        return True

    @staticmethod
    def _has_genre(track: Dict[str, Any], genre_name: str) -> bool:
        wanted = genre_name.strip().lower()
        return bool(wanted) and any(wanted == genre.lower() for genre in track.get("genres", []))

    def _genre_rule(self, track: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """De `genre_rules`-regel die op dit nummer van toepassing is, of None."""
        if not self.config.genre_rules:
            return None
        for genre in track.get("genres", []):
            rule = self.config.genre_rules.get(normalise_genre(genre))
            if rule is not None:
                return rule
        return None

    def _genre_rule_flag(self, track: Dict[str, Any], flag: str) -> bool:
        """True als één van de genres van dit nummer `flag` op true heeft staan."""
        if not self.config.genre_rules:
            return False
        for genre_key in self._track_genre_keys(track):
            rule = self.config.genre_rules.get(genre_key)
            if rule and rule.get(flag):
                return True
        return False

    @staticmethod
    def _track_genre_keys(track: Dict[str, Any]) -> List[str]:
        return [normalise_genre(genre) for genre in track.get("genres", [])]

    def _may_repeat_in_session(self, track: Dict[str, Any]) -> bool:
        rule = self._genre_rule(track)
        return bool(rule and rule.get("exempt_from_history", True))

    @staticmethod
    def _artist_ids(track: Dict[str, Any]) -> set:
        return {int(artist_id) for artist_id in track.get("artist_ids", []) if str(artist_id).isdigit()}

    def _shares_recent_artist(
        self,
        track: Dict[str, Any],
        recent_tracks: Sequence[Dict[str, Any]],
        artist_window: int,
    ) -> bool:
        if artist_window <= 0:
            return False

        track_artist_ids = self._artist_ids(track)
        if not track_artist_ids:
            return False

        for recent_track in recent_tracks[-artist_window:]:
            if track_artist_ids.intersection(self._artist_ids(recent_track)):
                return True
        return False

    def _recent_queue_tracks(
        self,
        connection: sqlite3.Connection,
        current_queue_ids: Sequence[int],
        artist_window: int,
    ) -> List[Dict[str, Any]]:
        if artist_window <= 0 or not current_queue_ids:
            return []

        queue_tail_ids = [int(track_id) for track_id in current_queue_ids[-artist_window:] if str(track_id).isdigit()]
        if not queue_tail_ids:
            return []

        queue_metadata = self._fetch_metadata(connection, queue_tail_ids)
        return [queue_metadata[track_id] for track_id in queue_tail_ids if track_id in queue_metadata]

    def choose_start_track(
        self,
        playlist_name: str,
        player_id: str,
        current_queue_ids: Sequence[int],
        preferred_genre: str,
    ) -> Optional[Dict[str, Any]]:
        if not preferred_genre:
            return None

        playlist = self.config.resolve_playlist_definition(playlist_name)
        resolved_playlist_id = playlist.identifier
        sql_text = playlist.sql_path.read_text(encoding="utf-8")
        history_ids = set(self.state_store.history_for_player(player_id, playlist_name))
        current_ids = {int(track_id) for track_id in current_queue_ids}

        with self._connect() as connection:
            candidate_limit = max(playlist.initial_count * self.config.candidate_multiplier * 3, 80)
            query = self._prepare_sql(sql_text, player_id, candidate_limit)
            rows = connection.execute(query).fetchall()
            track_ids = [int(row[0]) for row in rows if row[0] is not None]
            metadata = self._fetch_metadata(connection, track_ids)

            for track_id in track_ids:
                if track_id in current_ids:
                    continue
                track = metadata.get(track_id)
                if not track:
                    continue
                if track_id in history_ids and not self._may_repeat_in_session(track):
                    continue
                if not self._passes_skip_rules(track):
                    continue
                if not self._passes_playlist_tempo_rules(resolved_playlist_id, track):
                    continue
                if self._has_genre(track, preferred_genre):
                    return track

        return None

    def choose_tracks(self, playlist_name: str, player_id: str, desired_count: int, current_queue_ids: Sequence[int]) -> List[Dict[str, Any]]:
        playlist = self.config.resolve_playlist_definition(playlist_name)
        resolved_playlist_id = playlist.identifier
        sql_text = playlist.sql_path.read_text(encoding="utf-8")
        history_track_ids = self.state_store.history_for_player(player_id, playlist_name)
        history_ids = set(history_track_ids)
        current_ids = {int(track_id) for track_id in current_queue_ids}
        desired_count = max(1, desired_count)
        artist_window = playlist.artist_repeat_window_tracks
        if artist_window is None:
            artist_window = self.config.artist_repeat_window_tracks

        # Genres met een maximum in de wachtrij (bijv. NewYear: 1). Zo komen
        # twee Nieuwjaarsnummers nooit achter elkaar, ook niet als de SQL ze
        # in dezelfde batch aanlevert.
        genre_limits = {
            key: int(rule.get("max_in_queue", 0) or 0)
            for key, rule in self.config.genre_rules.items()
            if int(rule.get("max_in_queue", 0) or 0) > 0
        }

        selected: List[Dict[str, Any]] = []
        exhausted_once = False

        with self._connect() as connection:
            recent_history_ids = history_track_ids[-artist_window:] if artist_window > 0 else []
            recent_history_metadata = self._fetch_metadata(connection, recent_history_ids)
            recent_tracks_seed = [recent_history_metadata[track_id] for track_id in recent_history_ids if track_id in recent_history_metadata]
            recent_tracks_seed.extend(self._recent_queue_tracks(connection, current_queue_ids, artist_window))

            genre_in_queue: Dict[str, int] = {}
            if genre_limits:
                queue_metadata = self._fetch_metadata(connection, list(current_ids))
                for queue_track in queue_metadata.values():
                    for genre_key in self._track_genre_keys(queue_track):
                        if genre_key in genre_limits:
                            genre_in_queue[genre_key] = genre_in_queue.get(genre_key, 0) + 1

            for allow_artist_repeats in [False]:
                attempts = 0
                recent_tracks = list(recent_tracks_seed) + list(selected)
                while len(selected) < desired_count and attempts < 4:
                    candidate_limit = max(desired_count * self.config.candidate_multiplier * (attempts + 1), desired_count)
                    query = self._prepare_sql(sql_text, player_id, candidate_limit)
                    LOGGER.debug(
                        "Selecting tracks for %s using %s on %s with limit %s",
                        playlist_name,
                        playlist.identifier,
                        player_id,
                        candidate_limit,
                    )
                    rows = connection.execute(query).fetchall()
                    track_ids = [int(row[0]) for row in rows if row[0] is not None]

                    if not track_ids and history_ids and self.config.history_reset_on_exhaustion and not exhausted_once:
                        LOGGER.info("Resetting session history for %s/%s because the candidate set was exhausted.", player_id, playlist_name)
                        self.state_store.clear_history(player_id, playlist_name)
                        history_ids.clear()
                        recent_tracks_seed.clear()
                        recent_tracks = list(selected)
                        exhausted_once = True
                        continue

                    metadata = self._fetch_metadata(connection, track_ids)
                    selected_before_attempt = len(selected)
                    artist_blocked_count = 0
                    genre_blocked_count = 0
                    for track_id in track_ids:
                        if len(selected) >= desired_count:
                            break
                        if track_id in current_ids:
                            continue
                        track = metadata.get(track_id)
                        if not track:
                            continue
                        # NewYear-achtige genres mogen binnen dezelfde sessie
                        # terugkomen; zonder dat speelt een genre met twee
                        # nummers elk nummer maar één keer per sessie.
                        may_repeat = self._may_repeat_in_session(track)
                        if track_id in history_ids and not may_repeat:
                            continue
                        if not self._passes_skip_rules(track):
                            continue
                        if not self._passes_playlist_tempo_rules(resolved_playlist_id, track):
                            continue
                        if any(
                            genre_limits.get(genre_key, 0)
                            and genre_in_queue.get(genre_key, 0) >= genre_limits[genre_key]
                            for genre_key in self._track_genre_keys(track)
                        ):
                            genre_blocked_count += 1
                            continue
                        if not allow_artist_repeats and not may_repeat and self._shares_recent_artist(track, recent_tracks, artist_window):
                            artist_blocked_count += 1
                            continue
                        selected.append(track)
                        recent_tracks.append(track)
                        history_ids.add(track_id)
                        current_ids.add(track_id)
                        for genre_key in self._track_genre_keys(track):
                            if genre_key in genre_limits:
                                genre_in_queue[genre_key] = genre_in_queue.get(genre_key, 0) + 1

                    if (
                        len(selected) == selected_before_attempt
                        and history_ids
                        and self.config.history_reset_on_exhaustion
                        and artist_blocked_count == 0
                        and genre_blocked_count == 0
                        and not exhausted_once
                    ):
                        LOGGER.info(
                            "Resetting session history for %s/%s because only already queued or filtered candidates remained.",
                            player_id,
                            playlist_name,
                        )
                        self.state_store.clear_history(player_id, playlist_name)
                        history_ids.clear()
                        recent_tracks_seed.clear()
                        recent_tracks = list(selected)
                        exhausted_once = True
                        continue

                    attempts += 1

                if len(selected) >= desired_count:
                    break

        return selected


class SessionManager:
    # Een speler die niet meer bij LMS bekend is (de telefoon-speler van LyrionJS als
    # de app dicht is, de laptop als hij uit staat) geeft elke ronde dezelfde fout.
    # De sessie blijft staan zodat hij vanzelf weer oppakt zodra de speler terug is,
    # maar het log hoort er niet van vol te lopen: max. 1 melding per kwartier.
    UNREACHABLE_LOG_INTERVAL_SECONDS = 900

    def __init__(self, config: EngineConfig, lms: LmsClient, state_store: StateStore, selector: TrackSelector):
        self.config = config
        self.lms = lms
        self.state_store = state_store
        self.selector = selector
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._disconnected_since: Dict[str, float] = {}
        self._unreachable_logged_at: Dict[str, float] = {}
        self._empty_queue_since: Dict[str, float] = {}
        self._manual_suspend_reason: Dict[str, str] = {}
        self._recover_after_disconnect: Dict[str, float] = {}
        self._last_recovery_attempt_at: Dict[str, float] = {}
        self._playback_progress_state: Dict[str, Dict[str, float]] = {}
        # Hoeveel opeenvolgende herstelpogingen zonder gezonde weergave er waren.
        # 1 = opnieuw openen, 2 = Cast-receiver power-cyclen, 3 = volgende track.
        self._stall_streak: Dict[str, int] = {}
        # Laatst geziene queue-index en hoe vaak LMS hem zonder weergave vooruit zette.
        # Dat gebeurt als het Cast-apparaat elke laadopdracht weigert: LMS skipt dan
        # door de hele wachtrij. Bijgevullen zou dat alleen maar verergeren.
        self._last_queue_index: Dict[str, int] = {}
        self._skip_storm: Dict[str, int] = {}
        # Houdt stop/trim en het bijvullen van de wachtrij uit elkaars vaarwater:
        # anders kan een top-up die al liep nét na de trim tracks toevoegen en
        # speelt de speler na "stop na dit nummer" gewoon door.
        self._session_lock = threading.RLock()
        # Laatste keer dat er echt werd afgespeeld; gebruikt om een lang slapende
        # Cast-receiver eerst schoon te herstarten voor we een stream laden.
        self._last_playback_at: Dict[str, float] = {}
        # Spelers buiten een engine-sessie (handmatig gestart) die op 0 s blijven hangen.
        self._unmanaged_stall_since: Dict[str, float] = {}
        # Een sprong in de wachtrij die via de API (Homey/Stream Deck) is gevraagd:
        # dat is geen skip-storm en mag de receiver dus niet power-cyclen.
        self._expected_skip_until: Dict[str, float] = {}
        # Laatst weggeschreven activiteit per speler (spaarzaam met db-schrijfacties).
        self._activity_note_at: Dict[str, tuple] = {}
        # Laatst gezette mute-stand per speler: LMS en de CastBridge lopen bij een
        # uitstaand apparaat soms achter, en dan zou een tweede druk op dezelfde
        # toets de verkeerde kant op redeneren.
        self._mute_state: Dict[str, tuple] = {}
        # Waar de weergave stond toen een sessie van buitenaf gestopt werd
        # (deurbel/live-feed op de Cast-speler). Wordt gebruikt door
        # /api/resume om op dezelfde plek verder te gaan.
        self._suspend_point: Dict[str, Dict[str, float]] = {}
        self._auto_resume_timers: List[threading.Timer] = []
        # Laatst gezien speelpositie per speler (voor als de onderbreking pas
        # opgemerkt wordt als de speler al op stop/0 staat).
        self._last_known_position: Dict[str, float] = {}
        # Als de engine zelf net gestopt heeft (power-cycle, release) mag de
        # automatische hervatting niet meteen weer aanzetten.
        self._self_stop_until: Dict[str, float] = {}
        # "Stop na dit nummer": bij welke queue-index de stop is aangevraagd. De
        # wachtrij wordt niet afgeknipt (dat laat een CastBridge het huidige
        # nummer opnieuw beginnen); zodra de index verandert of de timer afgaat,
        # stoppen we en gooien we de wachtrij leeg.
        self._stop_after_index: Dict[str, int] = {}
        self._stop_after_timers: List[threading.Timer] = []

    def start_background_loop(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run_loop, name="playlist-engine-loop", daemon=True)
        self._thread.start()

    def stop_background_loop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _clear_runtime_state(self, player_id: str) -> None:
        self._disconnected_since.pop(player_id, None)
        self._empty_queue_since.pop(player_id, None)
        self._manual_suspend_reason.pop(player_id, None)
        self._recover_after_disconnect.pop(player_id, None)
        self._last_recovery_attempt_at.pop(player_id, None)
        self._playback_progress_state.pop(player_id, None)
        self._stall_streak.pop(player_id, None)
        self._last_queue_index.pop(player_id, None)
        self._skip_storm.pop(player_id, None)
        self._expected_skip_until.pop(player_id, None)
        self._mute_state.pop(player_id, None)
        self._suspend_point.pop(player_id, None)
        self._last_known_position.pop(player_id, None)
        self._stop_after_index.pop(player_id, None)
        self._unreachable_logged_at.pop(player_id, None)

    def _note_unreachable_player(self, player_id: str) -> None:
        """Meld een onleesbare speler hooguit één keer per kwartier.

        De sessie blijft in de state-db staan (anders moet de gebruiker hem na
        terugkomst opnieuw starten); alleen de melding wordt getemperd. Is de
        speler niet bij LMS bekend, dan is dat geen storing maar een stand.
        """
        now = time.monotonic()
        last = self._unreachable_logged_at.get(player_id)
        if last is not None and now - last < self.UNREACHABLE_LOG_INTERVAL_SECONDS:
            return
        self._unreachable_logged_at[player_id] = now
        minutes = self.UNREACHABLE_LOG_INTERVAL_SECONDS // 60
        try:
            known = self.lms.find_player(None, player_id) is not None
        except RequestError:
            known = True
        if known:
            LOGGER.warning("Could not read LMS status for player %s", player_id)
        else:
            LOGGER.info(
                "Player %s is not known to LMS right now; keeping its session until it returns "
                "(this message repeats at most every %s minutes).",
                player_id,
                minutes,
            )

    def _can_attempt_recovery(self, player_id: str, now: float) -> bool:
        last_attempt_at = self._last_recovery_attempt_at.get(player_id, 0.0)
        if now - last_attempt_at < self.config.player_recovery_cooldown_seconds:
            return False
        self._last_recovery_attempt_at[player_id] = now
        return True

    def _prune_played_queue_entries(self, player_id: str, current_index: int) -> int:
        if not self.config.queue_pruning_enabled:
            return 0

        removable_count = max(current_index - self.config.queue_prune_keep_played_tracks, 0)
        if removable_count < self.config.queue_prune_min_tracks:
            return 0

        for _ in range(removable_count):
            self.lms.delete_track_at_index(player_id, 0)

        LOGGER.info(
            "Pruned %s played queue entries for %s; kept %s played tracks behind the current item.",
            removable_count,
            player_id,
            self.config.queue_prune_keep_played_tracks,
        )
        return removable_count

    def _clear_playback_progress_state(self, player_id: str) -> None:
        self._playback_progress_state.pop(player_id, None)

    def _power_cycle_receiver(self, player_id: str, index: int) -> None:
        """Laat de Cast-receiver opnieuw opzetten en hervat dezelfde track.

        Nodig wanneer de bridge wel mode=play meldt maar de weergavetijd op 0
        blijft staan: het Cast-apparaat heeft dan zelf een vastgelopen sessie
        en reageert niet meer op een gewone play/index.
        """
        # Dit is een engine-eigen stop; de automatische hervatting mag hier niet
        # doorheen fietsen.
        self._self_stop_until[player_id] = time.time() + 120.0
        try:
            self.lms.power_off(player_id)
            time.sleep(4.0)
            self.lms.power_on(player_id)
            time.sleep(2.0)
            self.lms.play_index(player_id, max(0, int(index)))
            self.lms.play(player_id)
        except RequestError as exc:
            LOGGER.warning("Could not power-cycle %s: %s", player_id, exc)

    def _reset_receiver(self, player_id: str) -> None:
        """Zet de receiver uit en weer aan, zonder iets te starten.

        Een Cast-apparaat dat uren stil heeft gestaan blijkt soms elke nieuwe
        laadopdracht te weigeren. Een verse receiver-sessie voorkomt dat.
        """
        try:
            self.lms.power_off(player_id)
            time.sleep(2.0)
            self.lms.power_on(player_id)
            time.sleep(1.0)
        except RequestError as exc:
            LOGGER.warning("Could not reset the receiver of %s: %s", player_id, exc)

    def _switch_off(self, player_id: str, player_name: Optional[str] = None) -> None:
        """Zet de speler uit, behalve als hij in `keep_powered_on` staat.

        Een Cast-speaker zonder scherm heeft niets aan `power 0`: de bridge laat
        het apparaat dan los en bij de volgende start moet de receiver opnieuw
        gelanceerd worden - en dan hoort de JBL zijn opstartgeluidje (de "pling").
        Door hem aan te laten blijft de Cast-sessie in leven.
        """
        naam = str(player_name or "").strip().lower()
        if naam and naam in self.config.keep_powered_on:
            LOGGER.info(
                "Player %s (%s) blijft aan na de stop; zo hoeft de receiver niet opnieuw te starten.",
                player_id,
                player_name,
            )
            return
        try:
            self.lms.power_off(player_id)
        except RequestError as exc:
            LOGGER.warning("Could not power off %s: %s", player_id, exc)

    def _release_mid_track(self, player_id: str, player_name: Optional[str] = None) -> None:
        """Zet een speler die nog midden in een nummer staat netjes uit.

        Alleen `power 0` laat in LMS een half-geopende stream achter. Bij de
        volgende start opende LMS die oude track dan meteen weer (twee
        `playlist open`-opdrachten) en sloeg de nieuwe laadopdracht daarna af:
        de speler bleef op time=0 hangen (2026-10-19 KantoorSpeaker,
        2026-11-11 Kantoor). Eerst stoppen en de wachtrij leegmaken, dan pas de
        speler uit, zodat er niets te heropenen valt.
        """
        try:
            self.lms.stop(player_id)
        except RequestError as exc:
            LOGGER.warning("Could not stop %s: %s", player_id, exc)
        try:
            self.lms.clear_queue(player_id)
        except RequestError as exc:
            LOGGER.warning("Could not clear the queue of %s: %s", player_id, exc)
        self._switch_off(player_id, player_name)
        self._self_stop_until[player_id] = time.time() + 60.0

    def _recover_stalled_playback(
        self,
        player_id: str,
        current_index: int,
        playback_time: float,
        current_track_id: Optional[int] = None,
        total_tracks: int = 0,
    ) -> None:
        streak = self._stall_streak.get(player_id, 0) + 1
        self._stall_streak[player_id] = streak

        if streak == 1 and playback_time <= 1.0:
            # De track is nooit begonnen (tijd blijft op 0): het Cast-apparaat
            # heeft de laadopdracht niet uitgevoerd. Opnieuw openen helpt dan
            # niet, de receiver moet opnieuw worden opgezet.
            LOGGER.warning(
                "Playback for %s never started (queue index %s, time %.2fs); power-cycling the Cast receiver.",
                player_id,
                current_index,
                playback_time,
            )
            self._power_cycle_receiver(player_id, current_index)
        elif streak == 1:
            LOGGER.warning(
                "Detected stalled playback for %s at queue index %s and time %.2fs; reopening the current track.",
                player_id,
                current_index,
                playback_time,
            )
            self.lms.play_index(player_id, current_index)
        elif streak == 2 and playback_time > 1.0 and total_tracks > current_index + 1:
            # Al eerder opnieuw geopend en nu weer stilgevallen op dezelfde track:
            # dan is deze track (of de stream ervan) het probleem, niet de
            # receiver. Nog een power-cycle kost minuten en helpt daar niet
            # tegen, dus meteen doorschuiven.
            LOGGER.warning(
                "Track %s (queue index %s) stalled twice in a row at time %.2fs; "
                "skipping to the next queue item instead of power-cycling again.",
                current_track_id,
                current_index,
                playback_time,
            )
            self._stall_streak.pop(player_id, None)
            self.lms.play_index(player_id, current_index + 1)
        elif streak == 2:
            LOGGER.warning(
                "Playback for %s is still stalled after reopening; power-cycling the Cast receiver.",
                player_id,
            )
            self._power_cycle_receiver(player_id, current_index)
        elif total_tracks > current_index + 1:
            # Ook na een power-cycle geen vooruitgang: dan is deze track zelf
            # het probleem (bijv. een bestand dat nooit zijn einde bereikt).
            LOGGER.warning(
                "Playback for %s is stuck again on track %s (queue index %s, time %.2fs); "
                "skipping to the next queue item instead of replaying it.",
                player_id,
                current_track_id,
                current_index,
                playback_time,
            )
            self._stall_streak.pop(player_id, None)
            self.lms.play_index(player_id, current_index + 1)
        else:
            LOGGER.warning(
                "Playback for %s is still stuck on its last queue item; power-cycling again.",
                player_id,
            )
            self._stall_streak.pop(player_id, None)
            self._power_cycle_receiver(player_id, current_index)

        self._clear_playback_progress_state(player_id)

    def _handle_playback_progress(
        self,
        player_id: str,
        now: float,
        mode: str,
        connected: int,
        queue_intact: bool,
        current_index: int,
        playback_time: float,
        current_track_id: Optional[int] = None,
        total_tracks: int = 0,
        allow_recovery: bool = True,
    ) -> bool:
        """Volgt de weergavevoortgang en herstelt een stilgevallen speler.

        Geeft True terug wanneer de speler langer dan de grace-periode stilstaat.
        Met allow_recovery=False wordt er niets hersteld; de aanroeper beslist dan
        zelf wat er gebeurt (gebruikt door "stop na dit nummer").
        """
        if not self.config.stalled_playback_detection_enabled:
            self._clear_playback_progress_state(player_id)
            return False

        if mode != "play" or connected == 0 or not queue_intact:
            self._clear_playback_progress_state(player_id)
            return False

        state = self._playback_progress_state.get(player_id)
        if not state:
            self._playback_progress_state[player_id] = {
                "observed_at": now,
                "current_index": float(current_index),
                "playback_time": playback_time,
                "stalled_since": now,
            }
            return False

        previous_index = int(float(state.get("current_index", -1)))
        previous_time = float(state.get("playback_time", 0.0))
        previous_observed_at = float(state.get("observed_at", now))
        stalled_since = float(state.get("stalled_since", now))
        elapsed_wall = max(now - previous_observed_at, 0.0)
        elapsed_playback = playback_time - previous_time

        if current_index != previous_index or elapsed_playback > self.config.stalled_playback_progress_tolerance_seconds:
            stalled_since = now
        elif elapsed_playback < -1.0:
            stalled_since = now

        # De weergave loopt al een tijd normaal door, dus de eerdere
        # herstelpogingen zijn geslaagd en de teller mag terug naar nul.
        if elapsed_playback > self.config.stalled_playback_progress_tolerance_seconds and playback_time > 45:
            if self._stall_streak.pop(player_id, None) is not None:
                LOGGER.info("Playback for %s recovered; resetting the stall counter.", player_id)

        state.update(
            {
                "observed_at": now,
                "current_index": float(current_index),
                "playback_time": playback_time,
                "stalled_since": stalled_since,
            }
        )

        if elapsed_wall < max(self.config.poll_interval_seconds - 1, 1):
            return False

        # Een track die nooit op gang komt, is meestal een geweigerde laadopdracht
        # van het Cast-apparaat. Daar hoeven we niet de volledige grace-periode
        # op te wachten.
        grace_seconds = (
            self.config.stalled_playback_start_grace_seconds
            if playback_time <= 1.0
            else self.config.stalled_playback_grace_seconds
        )
        if now - stalled_since < grace_seconds:
            return False

        if not allow_recovery:
            return True

        if not self._can_attempt_recovery(player_id, now):
            return False

        self._recover_stalled_playback(
            player_id, current_index, playback_time, current_track_id, total_tracks
        )
        return True

    def _build_session_tracks(
        self,
        session: Dict[str, Any],
        current_queue_ids: Sequence[int],
        desired_count: int,
    ) -> List[Dict[str, Any]]:
        playlist_name = str(session["playlist_name"])
        player_id = str(session["player_id"])
        playlist = self.config.playlist_definition(playlist_name)
        effective_playlist = self.config.resolve_playlist_definition(playlist_name)

        tracks: List[Dict[str, Any]] = []
        start_track = self.selector.choose_start_track(
            playlist_name,
            player_id,
            current_queue_ids,
            effective_playlist.start_with_genre or playlist.start_with_genre,
        )
        if start_track:
            tracks.append(start_track)
            current_queue_ids = list(current_queue_ids) + [start_track["id"]]

        remaining_count = max(int(desired_count) - len(tracks), 0)
        if remaining_count > 0:
            tracks.extend(self.selector.choose_tracks(playlist_name, player_id, remaining_count, current_queue_ids))
        return tracks

    def _recover_session(self, session: Dict[str, Any], reason: str) -> bool:
        player_id = str(session["player_id"])
        desired_count = max(int(session.get("initial_count") or self.config.default_initial_count), 1)
        tracks = self._build_session_tracks(session, [], desired_count)
        if not tracks:
            LOGGER.warning("Could not recover managed session for %s because no replacement tracks were available.", player_id)
            return False

        self.lms.power_on(player_id)
        with self._session_lock:
            actuele_sessie = self.state_store.get_session(player_id)
            if actuele_sessie is None or actuele_sessie.get("stop_after_track"):
                LOGGER.info(
                    "Not rebuilding the queue for %s because the session was stopped in the meantime.",
                    player_id,
                )
                return False
            self.lms.play_track(player_id, tracks[0]["id"])
            self.lms.add_tracks(player_id, [track["id"] for track in tracks[1:]])
            self.lms.play(player_id)
            self.state_store.add_history(
                player_id, str(session["playlist_name"]), [track["id"] for track in tracks]
            )

        self._empty_queue_since.pop(player_id, None)
        self._manual_suspend_reason.pop(player_id, None)
        self._recover_after_disconnect.pop(player_id, None)
        LOGGER.info(
            "Recovered managed session for %s on %s after %s with %s tracks.",
            player_id,
            session["playlist_name"],
            reason,
            len(tracks),
        )
        return True

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.maintain_sessions()
            except Exception:
                LOGGER.exception("Unexpected error in maintenance loop")
            self._stop_event.wait(self.config.poll_interval_seconds)

    def maintain_sessions(self) -> None:
        now = time.time()
        for session in self.state_store.list_sessions():
            player_id = session["player_id"]
            try:
                status = self.lms.status(player_id)
            except RequestError:
                self._note_unreachable_player(player_id)
                continue
            self._unreachable_logged_at.pop(player_id, None)

            mode = str(status.get("mode") or "").lower()
            power = int(status.get("power") if status.get("power") is not None else 1)
            connected = int(status.get("connected") if status.get("connected") is not None else 1)

            # Onthouden wie het laatst speelde, zodat een kamerbrede knop weet welke
            # van de spelers in die kamer hij moet aansturen.
            if mode in {"play", "pause"}:
                self._note_activity(player_id, session.get("player_name"), mode)

            queue_ids = [int(item["id"]) for item in status.get("playlist_loop", []) if str(item.get("id", "")).isdigit()]
            current_index = int(status.get("playlist_cur_index") or 0)
            playback_time = float(status.get("time") or 0.0)
            total_tracks = max(int(status.get("playlist_tracks") or 0), len(queue_ids))
            current_track_id = queue_ids[current_index] if 0 <= current_index < len(queue_ids) else None
            remaining = max(total_tracks - current_index - 1, 0)
            queue_intact = total_tracks > 0 or bool(queue_ids)
            queued_from_current = queue_ids[current_index:] if 0 <= current_index < len(queue_ids) else queue_ids

            if session.get("stop_after_track"):
                # "Stop na het huidige nummer": de wachtrij wordt NIET meer
                # afgeknipt. Bij een CastBridge liet `playlist delete` LMS het
                # huidige nummer opnieuw openen en vanaf 0 beginnen, waardoor het
                #zelfde liedje nog een keer speelde (gezien op 6 december, 13:22).
                # In plaats daarvan onthouden we bij welke index de stop is
                # aangevraagd en ronden we af zodra die track klaar is: de timer
                # hieronder doet dat op tijd, en deze lus vangt het op als LMS al
                # naar de volgende track is doorgeschoven (of na een herstart).
                if mode in {"stop", "pause"}:
                    self._finalize_stop_after_track(player_id, f"mode={mode}")
                    continue

                verwacht = self._stop_after_index.get(player_id)
                if verwacht is None:
                    # Bijv. na een herstart van de engine: de wachtrij stond al
                    # stil of het nummer was al begonnen. Onthoud de index en
                    # plan de timer opnieuw, zodat we niet op de lus hoeven te
                    # wachten.
                    self._stop_after_index[player_id] = current_index
                    resterend = self._seconds_left(player_id)
                    if resterend is not None:
                        self._schedule_stop_after_track(player_id, resterend)
                elif current_index != verwacht:
                    LOGGER.info(
                        "Stop-after-track: %s is doorgeschoven van index %s naar %s; stoppen.",
                        player_id,
                        verwacht,
                        current_index,
                    )
                    self._finalize_stop_after_track(player_id, "next track started")
                    continue
                else:
                    # Het nummer kan ook afgelopen zijn zonder dat LMS doorschuift:
                    # een CastBridge blijft soms op het laatste moment staan
                    # (mode=play, tijd == duratie). Dan meteen afronden in plaats
                    # van de stall-detectie (45 s) af te wachten.
                    duration = float(status.get("duration") or 0)
                    if mode == "play" and duration > 0 and playback_time >= duration - 1.0:
                        LOGGER.info(
                            "Stop-after-track: %s staat op het einde van het nummer (%.1f/%.1f s); stoppen.",
                            player_id,
                            playback_time,
                            duration,
                        )
                        self._finalize_stop_after_track(player_id, "einde van het nummer")
                        continue

                # Een sessie met deze vlag wordt niet meer bijgevuld, dus een
                # vastgelopen speler zou hier anders uren blijven hangen. Als de
                # weergave niet vooruitkomt, is de opdracht "stop" alsnog uitgevoerd.
                if mode == "play" and self._handle_playback_progress(
                    player_id,
                    now,
                    mode,
                    connected,
                    queue_intact,
                    current_index,
                    playback_time,
                    current_track_id,
                    total_tracks,
                    allow_recovery=False,
                ):
                    LOGGER.info(
                        "Stop-after-track session for %s is not progressing; powering the player off.",
                        player_id,
                    )
                    # De speler stond hier nog in mode=play, dus niet alleen de
                    # stroom eraf: ook stoppen en de wachtrij leegmaken.
                    self._finalize_stop_after_track(player_id, "not progressing")
                elif mode in {"pause", "stop"}:
                    self._clear_playback_progress_state(player_id)
                continue

            if connected == 0:
                self._clear_playback_progress_state(player_id)
                if player_id not in self._disconnected_since:
                    LOGGER.warning("Player %s disconnected; keeping the managed session active for recovery.", player_id)
                    self._disconnected_since[player_id] = now
                self._empty_queue_since.pop(player_id, None)
                continue

            disconnected_at = self._disconnected_since.pop(player_id, None)
            if disconnected_at is not None:
                self._recover_after_disconnect[player_id] = now
                LOGGER.info("Player %s reconnected after %.0fs; evaluating managed session recovery.", player_id, now - disconnected_at)

            if power == 0:
                self._clear_playback_progress_state(player_id)
                if self._manual_suspend_reason.get(player_id) != "power_off":
                    LOGGER.info("Keeping managed session for %s idle because the player power is off.", player_id)
                self._manual_suspend_reason[player_id] = "power_off"
                self._empty_queue_since.pop(player_id, None)
                continue

            recovered_after_disconnect = player_id in self._recover_after_disconnect

            if mode in {"pause", "stop"} and queue_intact and not recovered_after_disconnect:
                self._clear_playback_progress_state(player_id)
                suspend_reason = f"{mode}_with_queue"
                # Bewaar waar de weergave stond, zodat een onderbreking van buiten
                # (deurbel/live-feed) later op dezelfde plek hervat kan worden.
                # De status op dit moment is often al "stop met tijd 0" (de speler
                # is dan al door de feed overgenomen); dan gebruiken we de laatst
                # bekende positie uit de vorige ronde.
                positie = playback_time if playback_time > 3.0 else self._last_known_position.get(player_id, 0.0)
                if positie > 3.0:
                    self._suspend_point[player_id] = {
                        "index": current_index,
                        "position": positie,
                        "at": now,
                    }
                if self._manual_suspend_reason.get(player_id) != suspend_reason:
                    LOGGER.info(
                        "Keeping managed session for %s suspended because player state is mode=%s with queue intact.",
                        player_id,
                        mode,
                    )
                    if self.config.auto_resume_after_suspend_seconds > 0:
                        self._schedule_auto_resume(player_id, self.config.auto_resume_after_suspend_seconds)
                self._manual_suspend_reason[player_id] = suspend_reason
                self._empty_queue_since.pop(player_id, None)
                continue

            if recovered_after_disconnect and queue_intact and mode != "play":
                self._clear_playback_progress_state(player_id)
                if self._manual_suspend_reason.get(player_id):
                    # De gebruiker heeft zelf gestopt/gepauzeerd. Een Cast-apparaat
                    # dat daarna loskoppelt en weer terugkomt mag dat niet ongedaan
                    # maken; anders begint de muziek vanzelf opnieuw.
                    LOGGER.info(
                        "Not resuming %s after reconnect because it was stopped or paused by the user.",
                        player_id,
                    )
                    continue
                if self.config.player_recovery_enabled and self._can_attempt_recovery(player_id, now):
                    LOGGER.info("Resuming playback for %s after reconnect because the managed queue is still intact.", player_id)
                    self.lms.play(player_id)
                continue

            if not queue_intact:
                self._clear_playback_progress_state(player_id)
                if self._manual_suspend_reason.get(player_id):
                    LOGGER.info("Stopping managed session for %s because a manually suspended queue was cleared.", player_id)
                    self.state_store.stop_session(player_id)
                    self._clear_runtime_state(player_id)
                    continue

                empty_since = self._empty_queue_since.setdefault(player_id, now)
                if not self.config.player_recovery_enabled:
                    LOGGER.warning("Managed session for %s lost its queue but automatic recovery is disabled.", player_id)
                    continue
                if now - empty_since < self.config.player_recovery_grace_seconds:
                    continue
                if not self._can_attempt_recovery(player_id, now):
                    continue
                self._recover_session(session, f"queue empty while mode={mode or 'unknown'} power={power}")
                continue

            self._empty_queue_since.pop(player_id, None)

            if mode == "play":
                if player_id in self._manual_suspend_reason:
                    LOGGER.info("Resuming managed session monitoring for %s after the player returned to play.", player_id)
                self._manual_suspend_reason.pop(player_id, None)
                self._recover_after_disconnect.pop(player_id, None)

                previous_index = self._last_queue_index.get(player_id)
                self._last_queue_index[player_id] = current_index
                skip_from_remote = False
                if previous_index is not None and current_index > previous_index:
                    if self._expected_skip_until.get(player_id, 0.0) >= now:
                        # Deze sprong kwam van een knop, niet van een apparaat dat
                        # elke stream weigert; dus geen skip-storm tellen.
                        skip_from_remote = True
                        self._expected_skip_until.pop(player_id, None)
                        LOGGER.info(
                            "Queue index for %s moved to %s after a remote skip; not counting it as a skip storm.",
                            player_id,
                            current_index,
                        )
                if skip_from_remote:
                    self._skip_storm.pop(player_id, None)
                elif playback_time <= 1.0 and previous_index is not None and current_index > previous_index:
                    self._skip_storm[player_id] = self._skip_storm.get(player_id, 0) + 1
                else:
                    self._skip_storm.pop(player_id, None)

                if self._skip_storm.get(player_id, 0) >= 2:
                    # Het apparaat weigert elke stream: stop de skip-lus en zet de
                    # receiver opnieuw op in plaats van de wachtrij te blijven vullen.
                    LOGGER.warning(
                        "LMS is skipping through the queue on %s (index %s -> %s, playback time 0s); "
                        "stopping the skip loop and power-cycling the Cast receiver.",
                        player_id,
                        previous_index,
                        current_index,
                    )
                    try:
                        self.lms.stop(player_id)
                    except RequestError as exc:
                        LOGGER.warning("Could not stop %s: %s", player_id, exc)
                    self._power_cycle_receiver(player_id, current_index)
                    self._skip_storm.pop(player_id, None)
                    self._last_queue_index.pop(player_id, None)
                    self._clear_playback_progress_state(player_id)
                    continue

                self._handle_playback_progress(
                    player_id,
                    now,
                    mode,
                    connected,
                    queue_intact,
                    current_index,
                    playback_time,
                    current_track_id,
                    total_tracks,
                )
                if playback_time > 1.0:
                    self._last_playback_at[player_id] = now
                    self._last_known_position[player_id] = playback_time
                self._prune_played_queue_entries(player_id, current_index)
            elif mode in {"pause", "stop"}:
                self._clear_playback_progress_state(player_id)
                continue

            if remaining > int(session["low_watermark"]):
                continue

            if self._skip_storm.get(player_id):
                # Niet bijvullen terwijl LMS de wachtrij aan het doorskippen is.
                continue

            tracks = self.selector.choose_tracks(
                playlist_name=session["playlist_name"],
                player_id=player_id,
                desired_count=int(session["topup_count"]),
                current_queue_ids=queued_from_current,
            )
            if not tracks:
                LOGGER.warning("No top-up tracks found for %s on %s", session["playlist_name"], player_id)
                continue

            with self._session_lock:
                # De keuze hierboven kan even geduurd hebben; controleer opnieuw of
                # er in de tussentijd geen stop is aangevraagd.
                actuele_sessie = self.state_store.get_session(player_id)
                if actuele_sessie is None or actuele_sessie.get("stop_after_track"):
                    LOGGER.info(
                        "Not topping up %s because the session was stopped in the meantime.",
                        player_id,
                    )
                    continue

                self.lms.add_tracks(player_id, [track["id"] for track in tracks])

                if remaining == 0:
                    self.lms.play(player_id)
                self.state_store.add_history(
                    player_id, session["playlist_name"], [track["id"] for track in tracks]
                )
            LOGGER.info("Added %s tracks to %s on %s", len(tracks), session["playlist_name"], player_id)

        self._track_room_activity(now)
        self._watch_unmanaged_players(now)

    def _watch_unmanaged_players(self, now: float) -> None:
        """Red handmatig gestarte Cast-spelers die op 0 s blijven hangen.

        De sessiebeheerder dekt alleen spelers met een engine-sessie. Start je
        handmatig een liedje op een Cast-speler waarvan de receiver net is
        losgelaten, dan blijft LMS soms 'play' melden met de tijd op 0 en doet
        niemand iets. Deze controle power-cyclet zo'n speler eenmalig.
        """
        if not self.config.stalled_playback_detection_enabled:
            return

        managed = {session["player_id"] for session in self.state_store.list_sessions()}
        try:
            players = self.lms.list_players()
        except RequestError:
            return

        drempel = max(25, int(self.config.stalled_playback_start_grace_seconds))
        for player in players:
            player_id = player.get("playerid")
            if not player_id or player_id in managed:
                self._unmanaged_stall_since.pop(player_id, None)
                continue
            if str(player.get("modelname") or "") != "CastBridge":
                continue
            try:
                status = self.lms.status(player_id)
            except RequestError:
                continue

            mode = str(status.get("mode") or "").lower()
            playback_time = float(status.get("time") or 0.0)
            if mode != "play" or playback_time > 1.0:
                self._unmanaged_stall_since.pop(player_id, None)
                continue

            sinds = self._unmanaged_stall_since.setdefault(player_id, now)
            if now - sinds < drempel:
                continue
            if not self._can_attempt_recovery(player_id, now):
                continue

            LOGGER.warning(
                "Player %s is not managed by the engine but has been stuck at %.2fs; power-cycling the Cast receiver.",
                player_id,
                playback_time,
            )
            self._power_cycle_receiver(player_id, int(status.get("playlist_cur_index") or 0))
            self._unmanaged_stall_since.pop(player_id, None)

    def _note_activity(self, player_id: str, player_name: Optional[str], mode: str) -> None:
        """Onthoudt dat deze speler nu speelt of pauzeert.

        Maximaal één schrijfactie per twee minuten per speler (behalve als de
        modus wisselt): de tijd binnen één sessie is niet interessant, de
        volgorde tussen spelers in dezelfde kamer wel.
        """
        now = time.time()
        previous = self._activity_note_at.get(player_id)
        if previous and previous[0] == mode and now - float(previous[1]) < 120:
            return
        self._activity_note_at[player_id] = (mode, now)
        try:
            self.state_store.note_player_activity(player_id, str(player_name or ""), mode)
        except sqlite3.Error as exc:
            LOGGER.warning("Could not store the activity of %s: %s", player_id, exc)

    def _track_room_activity(self, now: float) -> None:
        """Houdt de laatst-actief-tijd bij van kamerspelers zonder engine-sessie.

        Spelers met een sessie worden al elke ronde bekeken; hier gaat het om
        bijvoorbeeld de laptop die handmatig speelt.
        """
        if not self.config.rooms:
            return
        try:
            players = self.lms.list_players()
        except RequestError:
            return

        managed = {session["player_id"] for session in self.state_store.list_sessions()}
        seen = set()
        for room in self.config.rooms.values():
            for reference in room.players:
                player = self._find_room_player(players, reference)
                if player is None:
                    continue
                player_id = player.get("playerid")
                if not player_id or player_id in managed or player_id in seen:
                    continue
                seen.add(player_id)
                try:
                    status = self.lms.status(player_id)
                except RequestError:
                    continue
                mode = str(status.get("mode") or "").lower()
                if mode in {"play", "pause"}:
                    self._note_activity(player_id, player.get("name"), mode)

    @staticmethod
    def _find_room_player(players: Sequence[Dict[str, Any]], reference: str) -> Optional[Dict[str, Any]]:
        """Zoekt een speler op playerid, dan op exacte naam, dan op een uniek deel van de naam."""
        wanted = str(reference or "").strip()
        if not wanted:
            return None
        for player in players:
            if player.get("playerid") == wanted:
                return player
        for player in players:
            if str(player.get("name") or "").strip().lower() == wanted.lower():
                return player
        partial = [player for player in players if wanted.lower() in str(player.get("name") or "").lower()]
        return partial[0] if len(partial) == 1 else None

    @staticmethod
    def _mixer_payload(status: Dict[str, Any]) -> Dict[str, Any]:
        """Volume en mute-stand uit een LMS-status.

        LMS geeft bij een gemute speler een NEGATIEF volume terug (-45 betekent
        45, gedempt), dus het teken bepaalt de mute-stand (LMS CLI: `mixer volume`).
        """
        raw = status.get("mixer volume")
        if raw in (None, ""):
            return {"volume": None, "muted": None}
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return {"volume": None, "muted": None}
        return {"volume": abs(int(round(value))), "muted": value < 0}

    def _pick_zone_member(self, members: List[Dict[str, Any]], room: RoomDefinition) -> Dict[str, Any]:
        """Kiest de speler die een kamerbrede knop moet aansturen.

        Volgorde: speelt nu > staat gepauzeerd > laatst actief > staat aan >
        standaardspeler van de kamer. Alleen op `power` afgaan werkt hier niet:
        squeezelite meldt `power=1` zolang de laptop aan staat, terwijl een
        Cast-speler tussen twee sessies uit staat.
        """
        activity: Dict[str, int] = {}
        for member in members:
            player_id = str(member["player"].get("playerid"))
            row = self.state_store.player_activity(player_id)
            activity[player_id] = int(row["last_active_at"]) if row else 0

        def mode_of(member: Dict[str, Any]) -> str:
            return str(member["status"].get("mode") or "").lower()

        def power_of(member: Dict[str, Any]) -> int:
            value = member["status"].get("power")
            return int(value) if value is not None else 1

        def activity_of(member: Dict[str, Any]) -> int:
            return activity.get(str(member["player"].get("playerid")), 0)

        for reason, group in (
            ("playing", [member for member in members if mode_of(member) == "play"]),
            ("paused", [member for member in members if mode_of(member) == "pause"]),
            ("last_active", [member for member in members if activity_of(member) > 0]),
        ):
            if group:
                chosen = max(group, key=lambda item: (activity_of(item), power_of(item)))
                return {"player": chosen["player"], "status": chosen["status"], "reason": reason}

        powered_on = [member for member in members if power_of(member) == 1]
        if powered_on:
            return {"player": powered_on[0]["player"], "status": powered_on[0]["status"], "reason": "powered_on"}

        default_name = str(room.default_player or "").strip().lower()
        if default_name:
            for member in members:
                if str(member["player"].get("name") or "").strip().lower() == default_name:
                    return {"player": member["player"], "status": member["status"], "reason": "default"}
        return {"player": members[0]["player"], "status": members[0]["status"], "reason": "first_member"}

    def _resolve_zone(
        self,
        room: Optional[str] = None,
        player_name: Optional[str] = None,
        player_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Bepaalt welke speler bij een verzoek hoort.

        Expliciete `player_name`/`player_id` wint altijd; met alleen `room` kiest
        de engine zelf (zie `_pick_zone_member`). Zonder beide wordt de enige
        spelende speler gebruikt, zodat één wereldwijde knop ook werkt.
        """
        room_definition: Optional[RoomDefinition] = None
        if room:
            room_definition = self.config.room_definition(room)
            if room_definition is None:
                known = ", ".join(sorted(item.name for item in self.config.rooms.values())) or "geen"
                raise RequestError(f"Onbekende room: {room} (bekend: {known})", HTTPStatus.NOT_FOUND)

        if player_name or player_id:
            player = self.lms.resolve_player(player_name, player_id)
            status = self.lms.status(player["playerid"])
            return {
                "player": player,
                "status": status,
                "resolved_by": "explicit",
                "room": room_definition.name if room_definition else None,
                "room_definition": room_definition,
                "members": [{"player": player, "status": status}],
            }

        players = self.lms.list_players()
        if room_definition is None:
            playing = [player for player in players if str(player.get("isplaying") or "0") == "1"]
            if len(playing) == 1:
                status = self.lms.status(playing[0]["playerid"])
                return {
                    "player": playing[0],
                    "status": status,
                    "resolved_by": "only_playing",
                    "room": None,
                    "room_definition": None,
                    "members": [{"player": playing[0], "status": status}],
                }
            raise RequestError(
                "Geef room of player_name mee (of zorg dat er precies één speler speelt).",
                HTTPStatus.BAD_REQUEST,
            )

        members: List[Dict[str, Any]] = []
        for reference in room_definition.players:
            player = self._find_room_player(players, reference)
            if player is None:
                continue
            try:
                status = self.lms.status(player["playerid"])
            except RequestError:
                continue
            members.append({"player": player, "status": status})

        if not members:
            raise RequestError(
                f"Geen van de spelers van {room_definition.name} is nu verbonden met LMS: "
                f"{', '.join(room_definition.players)}.",
                HTTPStatus.CONFLICT,
            )

        chosen = self._pick_zone_member(members, room_definition)
        return {
            "player": chosen["player"],
            "status": chosen["status"],
            "resolved_by": chosen["reason"],
            "room": room_definition.name,
            "room_definition": room_definition,
            "members": members,
        }

    def zone_state(self, room: str) -> Dict[str, Any]:
        """Welke speler is in deze kamer de actieve, en hoe staat hij ervoor?"""
        try:
            resolution = self._resolve_zone(room=room)
        except RequestError as exc:
            if exc.status != HTTPStatus.CONFLICT:
                raise
            # Niemand van deze kamer is verbonden: geldige stand, geen fout.
            offline = self._offline_payload(None, None, room=room)
            offline["members"] = []
            return offline

        members: List[Dict[str, Any]] = []
        for member in resolution["members"]:
            member_status = member["status"]
            mode = str(member_status.get("mode") or "").lower()
            payload: Dict[str, Any] = {
                "player_id": member["player"].get("playerid"),
                "player_name": member["player"].get("name"),
                "online": True,
                "mode": mode or None,
                "playing": mode == "play",
                "paused": mode == "pause",
                "power": member_status.get("power"),
            }
            payload.update(self._mixer_payload(member_status))
            members.append(payload)

        player = resolution["player"]
        chosen = resolution["status"]
        mode = str(chosen.get("mode") or "").lower()
        session = self.state_store.get_session(str(player["playerid"]))
        result: Dict[str, Any] = {
            "room": resolution["room"],
            "player_id": player.get("playerid"),
            "player_name": player.get("name"),
            "online": True,
            "resolved_by": resolution["resolved_by"],
            "mode": mode or None,
            "playing": mode == "play",
            "paused": mode == "pause",
            "power": chosen.get("power"),
            "playlist": session["playlist_name"] if session else None,
            "session": session is not None,
            "members": members,
        }
        result.update(self._mixer_payload(chosen))
        return result

    def _mark_remote_skip(self, player_id: str) -> None:
        """Een skip via de API is geen skip-storm; de receiver mag blijven staan."""
        self._expected_skip_until[player_id] = time.time() + 30.0
        self._skip_storm.pop(player_id, None)

    def _current_muted(self, player_id: str, status: Dict[str, Any]) -> Optional[bool]:
        """Mute-stand, met voorrang voor wat de engine zelf net zette.

        Een Cast-speler die uit staat krijgt `mixer muting` pas door als hij weer
        praat; de status kan dus kort de oude stand tonen. De eigen opdracht van de
        laatste seconden is dan betrouwbaarder dan de status.
        """
        muted = self._mixer_payload(status)["muted"]
        cached = self._mute_state.get(player_id)
        if cached and time.time() - float(cached[1]) < 5.0:
            return bool(cached[0])
        return muted

    def _wait_for_mute(self, player_id: str, expected: bool, status: Dict[str, Any], attempts: int = 4) -> Dict[str, Any]:
        """Leest de mute-stand opnieuw tot LMS hem bevestigt (max ~1 s)."""
        for _ in range(attempts):
            if self._mixer_payload(status)["muted"] in (None, expected):
                return status
            time.sleep(0.25)
            try:
                status = self.lms.status(player_id)
            except RequestError:
                return status
        return status

    @staticmethod
    def _require_queue(player: Dict[str, Any], queue_tracks: int) -> None:
        if queue_tracks <= 0:
            raise RequestError(
                f"Er staat niets in de wachtrij van {player.get('name')}; start eerst een playlist.",
                HTTPStatus.CONFLICT,
            )

    @classmethod
    def _require_playing(cls, player: Dict[str, Any], mode: str, queue_tracks: int) -> None:
        """next/previous alleen tijdens weergave of pauze.

        LMS voert `playlist index +1` ook uit op een stilstaande speler en start
        dan de weergave; een transportknop hoort dat niet te doen.
        """
        cls._require_queue(player, queue_tracks)
        if mode not in {"play", "pause"}:
            raise RequestError(
                f"{player.get('name')} staat stil; next/previous zou de weergave starten. Gebruik play_pause.",
                HTTPStatus.CONFLICT,
            )

    def control_player(
        self,
        action: str,
        room: Optional[str] = None,
        player_name: Optional[str] = None,
        player_id: Optional[str] = None,
        value: Optional[int] = None,
        delta: Optional[int] = None,
        muted: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Volume, mute en transport voor één knop, met automatische spelerskeuze."""
        normalized = str(action or "").strip().lower().replace("-", "_").replace(" ", "_")
        if not normalized:
            raise RequestError("Missing required parameter: action")

        resolution = self._resolve_zone(room=room, player_name=player_name, player_id=player_id)
        player = resolution["player"]
        resolved_id = str(player["playerid"])
        status = resolution["status"]
        mode = str(status.get("mode") or "").lower()
        queue_tracks = max(int(status.get("playlist_tracks") or 0), len(status.get("playlist_loop") or []))
        room_definition = resolution["room_definition"]
        step = room_definition.volume_step if room_definition else 5
        volume = self._mixer_payload(status)["volume"]
        changed: Dict[str, Any] = {}
        target_muted: Optional[bool] = None

        if normalized in {"volume", "volume_set", "volume_up", "volume_down", "vol_up", "vol_down"}:
            if normalized in {"volume_up", "vol_up"}:
                target: Optional[int] = (volume if volume is not None else 0) + step
            elif normalized in {"volume_down", "vol_down"}:
                target = (volume if volume is not None else 0) - step
            elif value is not None:
                target = int(value)
            elif delta is not None:
                target = volume + int(delta) if volume is not None else None
            else:
                raise RequestError("Geef value of delta mee bij een volume-actie.")

            if target is None:
                # Geen bekende beginwaarde: laat LMS de stap zelf zetten.
                relative = int(delta) if delta is not None else (step if "up" in normalized else -step)
                self.lms.change_volume(resolved_id, relative)
            else:
                new_volume = max(0, min(100, int(target)))
                self.lms.set_volume(resolved_id, new_volume)
                changed = {"volume_from": volume, "volume_to": new_volume}

        elif normalized in {"mute", "mute_toggle", "mute_on", "mute_off", "muting"}:
            if normalized == "mute_on":
                target_muted = True
                self.lms.set_muting(resolved_id, 1)
            elif normalized == "mute_off":
                target_muted = False
                self.lms.set_muting(resolved_id, 0)
            elif muted is not None:
                target_muted = bool(muted)
                self.lms.set_muting(resolved_id, 1 if muted else 0)
            else:
                current_muted = self._current_muted(resolved_id, status)
                target_muted = None if current_muted is None else not current_muted
                # Bewust een toggle: zo wisselt de knop altijd, ook als de
                # gemeten stand even niet klopt.
                self.lms.set_muting(resolved_id, "toggle")
            if target_muted is not None:
                self._mute_state[resolved_id] = (target_muted, time.time())

        elif normalized in {"play_pause", "pause_toggle", "toggle_pause"}:
            if mode == "play":
                self.lms.pause(resolved_id)
            elif mode == "pause":
                self.lms.resume(resolved_id)
            else:
                self._require_queue(player, queue_tracks)
                self.lms.play(resolved_id)

        elif normalized == "play":
            if mode == "pause":
                self.lms.resume(resolved_id)
            elif mode != "play":
                self._require_queue(player, queue_tracks)
                self.lms.play(resolved_id)

        elif normalized == "pause":
            if mode == "play":
                self.lms.pause(resolved_id)

        elif normalized in {"next", "next_track", "skip"}:
            self._require_playing(player, mode, queue_tracks)
            self._mark_remote_skip(resolved_id)
            self.lms.next_track(resolved_id)

        elif normalized in {"previous", "prev", "previous_track", "back"}:
            self._require_playing(player, mode, queue_tracks)
            self._mark_remote_skip(resolved_id)
            self.lms.previous_track(resolved_id)

        else:
            raise RequestError(f"Onbekende actie: {action}", HTTPStatus.BAD_REQUEST)

        try:
            after = self.lms.status(resolved_id)
        except RequestError:
            after = status

        if target_muted is not None:
            after = self._wait_for_mute(resolved_id, target_muted, after)

        after_mode = str(after.get("mode") or "").lower()
        result: Dict[str, Any] = {
            "ok": True,
            "action": normalized,
            "room": resolution["room"],
            "player_id": resolved_id,
            "player_name": player.get("name"),
            "resolved_by": resolution["resolved_by"],
            "mode": after_mode or None,
            "playing": after_mode == "play",
            "paused": after_mode == "pause",
            "power": after.get("power"),
            "changed": changed,
        }
        mixer = self._mixer_payload(after)
        if target_muted is not None and mixer["muted"] not in (None, target_muted):
            # Het apparaat heeft de stand nog niet doorgegeven; toon wat er is
            # gevraagd en zeg eerlijk dat het nog niet bevestigd is.
            mixer["muted"] = target_muted
            changed["mute_confirmed"] = False
        result.update(mixer)
        LOGGER.info(
            "Control request: action=%s room=%s player=%s resolved_by=%s mode=%s volume=%s muted=%s",
            normalized,
            resolution["room"],
            player.get("name"),
            resolution["resolved_by"],
            result["mode"],
            result["volume"],
            result["muted"],
        )
        return result

    def start_playlist(self, playlist_name: str, player_name: Optional[str], player_id: Optional[str]) -> Dict[str, Any]:
        gestart_op = time.time()
        playlist = self.config.playlist_definition(playlist_name)
        effective_playlist = self.config.resolve_playlist_definition(playlist_name)
        player = self.lms.resolve_player(player_name, player_id)
        resolved_player_id = player["playerid"]
        resolved_player_name = player["name"]
        current_status = self.lms.status(resolved_player_id)
        was_powered_off = int(current_status.get("power") if current_status.get("power") is not None else 1) == 0
        queue_ids = [int(item["id"]) for item in current_status.get("playlist_loop", []) if str(item.get("id", "")).isdigit()]

        tracks: List[Dict[str, Any]] = []
        start_track = self.selector.choose_start_track(
            playlist_name,
            resolved_player_id,
            queue_ids,
            effective_playlist.start_with_genre or playlist.start_with_genre,
        )
        if start_track:
            tracks.append(start_track)
            queue_ids = list(queue_ids) + [start_track["id"]]

        remaining_count = max(playlist.initial_count - len(tracks), 0)
        if remaining_count > 0:
            tracks.extend(self.selector.choose_tracks(playlist_name, resolved_player_id, remaining_count, queue_ids))

        if not tracks:
            raise RequestError(f"Playlist {playlist_name} returned no tracks after filtering.", HTTPStatus.CONFLICT)

        gekozen_op = time.time()
        if queue_ids:
            # Een speler die nog een wachtrij van een vorige sessie heeft, laat
            # LMS bij het aanzetten de eerste track al openen. Komt de
            # playtracks-opdracht daar direct achteraan, dan breekt LMS die
            # voorbeluistering af en blijft de speler op time=0 hangen
            # (2026-10-19 KantoorSpeaker, 2026-11-11 Kantoor). De engine bouwt de
            # wachtrij hieronder toch helemaal opnieuw op, dus eerst opruimen.
            LOGGER.info(
                "Clearing the leftover queue on %s (%s tracks) before starting %s.",
                resolved_player_id,
                len(queue_ids),
                playlist_name,
            )
            try:
                self.lms.clear_queue(resolved_player_id)
            except RequestError as exc:
                LOGGER.warning("Could not clear the queue of %s: %s", resolved_player_id, exc)
        self.lms.power_on(resolved_player_id)

        idle_reset_after = self.config.receiver_reset_after_idle_seconds
        last_playback = self._last_playback_at.get(resolved_player_id)
        if last_playback is None:
            # Net herstart van de engine (of deze speler nog niet gezien): gebruik de
            # activiteit die de onderhoudslus in de state-db heeft opgeslagen. Zonder
            # dit leek elke speler "uren stil" en resetten we de receiver onnodig - en
            # juist dat lokte een skip-storm uit (2026-12-06, 13:37 Kantoor).
            opgeslagen = self.state_store.player_activity(resolved_player_id) or {}
            laatste_activiteit = opgeslagen.get("last_active_at")
            if laatste_activiteit:
                last_playback = float(laatste_activiteit)
                self._last_playback_at[resolved_player_id] = last_playback
        receiver_gereset = False
        if idle_reset_after > 0 and not was_powered_off and (
            last_playback is None or time.time() - last_playback > idle_reset_after
        ):
            # Alleen nodig als de receiver aan stond maar lang niets deed. Stond hij
            # al uit, dan is de power-on zelf al een verse sessie en kost een extra
            # power-cycle alleen maar tijd.
            LOGGER.info(
                "Player %s has not played for %s minutes; resetting the Cast receiver before starting.",
                resolved_player_id,
                idle_reset_after // 60,
            )
            self._reset_receiver(resolved_player_id)
            receiver_gereset = True

        klaar_met_receiver = time.time()
        with self._session_lock:
            self.lms.play_track(resolved_player_id, tracks[0]["id"])
            self.lms.add_tracks(resolved_player_id, [track["id"] for track in tracks[1:]])
            self.lms.play(resolved_player_id)

            self._clear_runtime_state(resolved_player_id)
            self.state_store.save_session(resolved_player_id, resolved_player_name, playlist_name, playlist)
            self.state_store.add_history(resolved_player_id, playlist_name, [track["id"] for track in tracks])
        wachtrij_gevuld_op = time.time()

        LOGGER.info(
            "Start %s on %s: select %.2fs, receiver %.2fs%s, queue %.2fs, total %.2fs",
            playlist_name,
            resolved_player_id,
            gekozen_op - gestart_op,
            klaar_met_receiver - gekozen_op,
            " (reset)" if receiver_gereset else "",
            wachtrij_gevuld_op - klaar_met_receiver,
            wachtrij_gevuld_op - gestart_op,
        )

        return {
            "player_id": resolved_player_id,
            "player_name": resolved_player_name,
            "playlist": playlist_name,
            "playlist_title": playlist.title,
            "resolved_playlist": effective_playlist.identifier,
            "resolved_playlist_title": effective_playlist.title,
            "queued_tracks": len(tracks),
            "tracks": tracks,
        }

    def preview_playlist(self, playlist_name: str, player_name: Optional[str], player_id: Optional[str], count: int) -> Dict[str, Any]:
        playlist = self.config.playlist_definition(playlist_name)
        effective_playlist = self.config.resolve_playlist_definition(playlist_name)
        player = self.lms.resolve_player(player_name, player_id)
        status = self.lms.status(player["playerid"])
        queue_ids = [int(item["id"]) for item in status.get("playlist_loop", []) if str(item.get("id", "")).isdigit()]
        current_index = int(status.get("playlist_cur_index") or 0)
        queued_from_current = queue_ids[current_index:] if 0 <= current_index < len(queue_ids) else queue_ids
        tracks = self.selector.choose_tracks(playlist_name, player["playerid"], count, queued_from_current)
        return {
            "player_id": player["playerid"],
            "player_name": player["name"],
            "playlist": playlist_name,
            "playlist_title": playlist.title,
            "resolved_playlist": effective_playlist.identifier,
            "resolved_playlist_title": effective_playlist.title,
            "tracks": tracks,
        }

    def stop_playlist(self, player_name: Optional[str], player_id: Optional[str], when: str = "now") -> Dict[str, Any]:
        player = self.lms.resolve_player(player_name, player_id)
        pid = player["playerid"]

        if when in {"hard", "hard-stop", "immediate", "force", "stop"}:
            # Direct helemaal stoppen: geen wachtrij meer, speler uit, sessie weg.
            self.hard_stop(pid)
            return {
                "player_id": pid,
                "player_name": player["name"],
                "stopped": True,
                "hard": True,
            }

        if when in {"track", "end-of-track", "after-track", "after_current_track"}:
            # Laat het huidige nummer afspelen en stop daarna.
            #
            # De wachtrij wordt meteen teruggeknipt tot het nummer dat nu speelt.
            # Dat is meteen zichtbaar in LMS ("hij gaat stoppen") en het volgende
            # nummer kan daardoor niet meer beginnen - er is niets meer na dit
            # nummer. Daarna zet de waker (of de onderhoudslus) de speler uit op
            # het moment dat dit nummer klaar is.
            with self._session_lock:
                status = self.lms.status(pid)
                mode = str(status.get("mode") or "").lower()
                if mode in {"stop", "pause"}:
                    # Er speelt niets meer, dus er valt niets af te maken: meteen afronden.
                    self._switch_off(pid, player["name"])
                    self.state_store.stop_session(pid)
                    self._clear_runtime_state(pid)
                    return {
                        "player_id": pid,
                        "player_name": player["name"],
                        "stopped": True,
                        "after_current_track": False,
                        "tracks_left_in_queue": int(status.get("playlist_tracks") or 0),
                    }

                index = int(status.get("playlist_cur_index") or 0)
                # Meteen afknippen tot het huidige nummer: zichtbaar in LMS en het
                # volgende nummer kan niet meer beginnen. De index blijft gelijk
                # (we verwijderen alleen wat erachter staat).
                behouden = self._trim_queue_to_current_track(pid, index)
                self._stop_after_index[pid] = index
                self.state_store.set_stop_after_track(pid, True)
                seconds_left = self._seconds_left(pid)
                if seconds_left is not None:
                    self._schedule_stop_after_track(pid, seconds_left)
                LOGGER.info(
                    "Stop after the current track on %s (index %s, nog %s s); wachtrij teruggebracht tot %s nummer.",
                    pid,
                    index,
                    "?" if seconds_left is None else f"{seconds_left:.0f}",
                    behouden,
                )
                return {
                    "player_id": pid,
                    "player_name": player["name"],
                    "stopped": True,
                    "after_current_track": True,
                    "current_index": index,
                    "seconds_left": seconds_left,
                    "tracks_left_in_queue": behouden,
                }

        self.state_store.stop_session(pid)
        self._clear_runtime_state(pid)
        return {
            "player_id": pid,
            "player_name": player["name"],
            "stopped": True,
        }

    def hard_stop(self, player_id: str, player_name: Optional[str] = None) -> None:
        """Stop de weergave direct: speler uit en sessie opruimen.

        Dit is de "nog een keer op de knop"-actie: geen wachtrij die doorloopt,
        geen automatische herstart.
        """
        with self._session_lock:
            try:
                self.lms.stop(player_id)
            except RequestError as exc:
                LOGGER.warning("Could not stop %s: %s", player_id, exc)
            try:
                self.lms.clear_queue(player_id)
            except RequestError as exc:
                LOGGER.warning("Could not clear the queue of %s: %s", player_id, exc)
            self._switch_off(player_id, player_name)
            self.state_store.stop_session(player_id)
            self._clear_runtime_state(player_id)
    def _offline_payload(
        self,
        name: Optional[str],
        player_id: Optional[str],
        room: Optional[str] = None,
        player: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Stand van een speler die nu niet met LMS verbonden is.

        Een laptop met squeezelite verdwijnt uit de spelerslijst zodra hij uit
        gaat; dat is voor Homey een normale stand (online: false), geen fout.
        """
        resolved_id = (player or {}).get("playerid") or player_id
        resolved_name = (player or {}).get("name") or name
        session = self.state_store.get_session(resolved_id) if resolved_id else None
        return {
            "player_id": resolved_id,
            "player_name": resolved_name,
            "room": room,
            "online": False,
            "resolved_by": "offline",
            "playing": False,
            "paused": False,
            "session": session is not None,
            "stop_pending": bool(session and session.get("stop_after_track")),
            "state": "offline",
            "playlist": session["playlist_name"] if session else None,
            "mode": None,
            "power": None,
            "volume": None,
            "muted": None,
        }

    def player_state(
        self,
        player_name: Optional[str],
        player_id: Optional[str],
        room: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Actuele stand van één speler, voor Homey-flows.

        `online` is false zodra de speler niet (meer) met LMS verbonden is, ook
        als hij nooit eerder gezien is. `playing` is true zodra LMS daadwerkelijk
        afspeelt, ook als dat buiten de engine om gaat. `session` zegt of de
        engine een playlist beheert. Met `room` kiest de engine zelf de speler.
        """
        if not room and not player_name and not player_id:
            raise RequestError("Geef player_name, player_id of room mee.")

        room_name: Optional[str] = None
        resolved_by = "explicit"
        if room:
            try:
                resolution = self._resolve_zone(room=room, player_name=player_name, player_id=player_id)
            except RequestError as exc:
                if exc.status != HTTPStatus.CONFLICT:
                    raise
                return self._offline_payload(player_name or player_id, None, room=room)
            player = resolution["player"]
            status = resolution["status"]
            resolved_by = resolution["resolved_by"]
            room_name = resolution["room"]
        else:
            player = self.lms.find_player(player_name, player_id)
            if player is None:
                return self._offline_payload(player_name or player_id, None)
            connected = player.get("connected")
            if connected is not None and int(connected) == 0:
                return self._offline_payload(player.get("name"), player.get("playerid"), player=player)
            try:
                status = self.lms.status(player["playerid"])
            except RequestError:
                return self._offline_payload(player.get("name"), player.get("playerid"), player=player)

        pid = player["playerid"]
        mode = str(status.get("mode") or "").lower()
        session = self.state_store.get_session(pid)
        playing = mode == "play"
        stop_pending = bool(session and session.get("stop_after_track"))

        if stop_pending:
            state = "stopping_after_track"
        elif session and playing:
            state = "playing"
        elif session:
            state = "suspended"
        elif playing:
            state = "external"
        else:
            state = "idle"

        payload = {
            "player_id": pid,
            "player_name": player["name"],
            "room": room_name,
            "online": True,
            "resolved_by": resolved_by,
            "playing": playing,
            "paused": mode == "pause",
            "session": session is not None,
            "stop_pending": stop_pending,
            "state": state,
            "playlist": session["playlist_name"] if session else None,
            "mode": mode or None,
            "power": status.get("power"),
        }
        payload.update(self._mixer_payload(status))
        return payload

    def announce_track(
        self,
        track_id: Any,
        player_name: Optional[str] = None,
        room: Optional[str] = None,
        immediate: bool = False,
    ) -> Dict[str, Any]:
        """Zet één nummer als *volgende* in de wachtrij van elke spelende speler.

        Bedoeld voor omroepen/notificaties: Homey stuurt één verzoek naar de
        engine in plaats van per speler een eigen flow met een LMS-insert.

        - Alleen spelers die op dit moment echt afspelen (mode=play) krijgen het
          nummer; stilstaande, gepauzeerde en offline spelers worden overgeslagen
          en staan met een reden in `skipped`.
        - Zonder `player_name`/`room` gaat het naar álle spelende spelers; met
          één van beide alleen naar die speler/kamer.
        - `immediate` (standaard false): het nummer wordt direct na het huidige
          nummer gezet en dat huidige nummer wordt overgeslagen, zodat de
          aankondiging meteen begint. Bedoeld voor alarmen en de deurbel.
        - Het nummer wordt niet gepland als het track_id onbekend is (404).
        """
        try:
            wanted = int(track_id)
        except (TypeError, ValueError):
            raise RequestError("track_id moet een getal zijn.")
        if wanted <= 0:
            raise RequestError("track_id moet een positief getal zijn.")

        title = self.selector.track_title(wanted)
        if not title:
            raise RequestError(f"Onbekend track_id: {wanted}", HTTPStatus.NOT_FOUND)

        if room:
            player = self._resolve_zone(room=room)["player"]
            players = [player]
        elif player_name:
            players = [self.lms.resolve_player(player_name, None)]
        else:
            players = self.lms.list_players()

        inserted: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []
        failed: List[Dict[str, Any]] = []

        for player in players:
            pid = str(player.get("playerid") or "")
            name = str(player.get("name") or pid)
            if not pid:
                skipped.append({"player_name": name or None, "player_id": None, "reason": "offline"})
                continue

            connected = player.get("connected")
            if connected is not None and int(connected) == 0:
                skipped.append({"player_name": name, "player_id": pid, "reason": "offline"})
                continue

            try:
                status = self.lms.status(pid)
            except RequestError as exc:
                skipped.append({"player_name": name, "player_id": pid, "reason": f"status: {exc}"})
                continue

            mode = str(status.get("mode") or "").lower()
            if mode != "play":
                skipped.append({"player_name": name, "player_id": pid, "reason": f"mode={mode or 'unknown'}"})
                continue

            try:
                self.lms.insert_track(pid, wanted)
            except RequestError as exc:
                failed.append({"player_name": name, "player_id": pid, "error": str(exc)})
                continue

            entry = {"player_name": name, "player_id": pid}
            if immediate:
                entry["immediate"] = self._start_announcement_now(pid, wanted)
                if not entry["immediate"]:
                    failed.append(
                        {
                            "player_name": name,
                            "player_id": pid,
                            "error": "kon niet naar de aankondiging springen",
                        }
                    )

            inserted.append(entry)

        LOGGER.info(
            "Announcement track %s (%s, %s): %d inserted, %d skipped, %d failed",
            wanted,
            title,
            "immediate" if immediate else "after current track",
            len(inserted),
            len(skipped),
            len(failed),
        )
        return {
            "ok": True,
            "track_id": wanted,
            "title": title,
            "immediate": bool(immediate),
            "inserted": inserted,
            "skipped": skipped,
            "failed": failed,
        }

    def _start_announcement_now(self, player_id: str, track_id: int, attempts: int = 5) -> bool:
        """Spring naar de net toegevoegde aankondiging en controleer dat hij speelt.

        `cmd:insert` en de sprong zijn twee losse LMS-verzoeken; die kunnen elkaar
        net kruisen (de insert is dan nog niet verwerkt terwijl de sprong al gaat),
        waardoor de speler voorbij de aankondiging schiet. Daarom zoeken we de
        aankondiging op in de wachtrij en springen we naar díe index, met een
        controle dat hij daarna ook echt als huidige track staat.
        """
        for _ in range(max(attempts, 1)):
            try:
                status = self.lms.status(player_id)
            except RequestError:
                return False

            current = int(status.get("playlist_cur_index") or 0)
            target: Optional[int] = None
            for item in status.get("playlist_loop") or []:
                if str(item.get("id")) != str(int(track_id)):
                    continue
                index = int(item.get("playlist index") or 0)
                if index >= current and (target is None or index < target):
                    target = index

            if target is None:
                # De insert is nog niet zichtbaar in de wachtrij; even wachten.
                time.sleep(0.25)
                continue

            if target == current:
                # Hij staat al te spelen.
                self._mark_remote_skip(player_id)
                return True

            # Eerst de skip markeren, dan springen: anders ziet de onderhoudslus de
            # sprong als skip-storm en power-cyclet hij de Cast-receiver.
            self._mark_remote_skip(player_id)
            try:
                self.lms.play_index(player_id, target)
            except RequestError:
                return False

            time.sleep(0.35)
            try:
                check = self.lms.status(player_id)
            except RequestError:
                return False
            if int(check.get("playlist_cur_index") or -1) == target:
                return True

        return False

    def _schedule_auto_resume(self, player_id: str, seconds: int) -> None:
        """Plan (optioneel) een automatische hervatting na een onderbreking."""
        timer = threading.Timer(max(seconds, 5), self._auto_resume, args=(player_id,))
        timer.daemon = True
        self._auto_resume_timers = self._auto_resume_timers[-20:] + [timer]
        timer.start()

    def _auto_resume(self, player_id: str) -> None:
        session = self.state_store.get_session(player_id)
        if session is None:
            return

        if time.time() < self._self_stop_until.get(player_id, 0.0):
            # De engine heeft hier zelf net gestopt (bijv. een receiver-reset);
            # dan niet tegenwerken.
            LOGGER.info("Geen automatische hervatting voor %s: de engine stopte hier zelf net.", player_id)
            return

        try:
            status = self.lms.status_brief(player_id)
        except RequestError:
            return
        if str(status.get("mode") or "").lower() == "play":
            return
        try:
            self.resume_suspended(None, player_id)
        except RequestError as exc:
            LOGGER.warning("Automatisch hervatten van %s lukte niet: %s", player_id, exc)

    def resume_suspended(
        self,
        player_name: Optional[str] = None,
        player_id: Optional[str] = None,
        room: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Hervat een sessie die van buitenaf gestopt is, op dezelfde plek.

        Bedoeld voor een onderbreking die de engine niet zelf veroorzaakte, zoals
        een deurbel-feed die de Cast-sessie overneemt: Homey roept dit aan als de
        feed klaar is. We zoeken het nummer en de positie van vóór de
        onderbreking op en gaan daar verder - dus niet het lied opnieuw vanaf 0.
        """
        if room and not (player_name or player_id):
            player = self._resolve_zone(room=room)["player"]
        else:
            player = self.lms.resolve_player(player_name, player_id)
        pid = player["playerid"]

        session = self.state_store.get_session(pid)
        if session is None:
            raise RequestError(
                "Er loopt geen playlist op deze speler; er valt niets te hervatten.",
                HTTPStatus.NOT_FOUND,
            )

        try:
            status = self.lms.status_brief(pid)
        except RequestError:
            status = {}

        if str(status.get("mode") or "").lower() == "play":
            return {
                "ok": True,
                "resumed": False,
                "reason": "playing",
                "player_id": pid,
                "player_name": player["name"],
            }

        punt = self._suspend_point.get(pid) or {}
        index = int(punt.get("index", status.get("playlist_cur_index") or 0))
        position = float(punt.get("position") or 0.0)

        power = status.get("power")
        if power is not None and int(power) == 0:
            self.lms.power_on(pid)

        self._manual_suspend_reason.pop(pid, None)
        self._mark_remote_skip(pid)

        # Starten en controleren of het ook echt loopt. Vlak na een overname is de
        # bridge soms nog bezig de receiver op te starten; dan verdwijnt `play`
        # in het niets en blijft de tijd op de oude positie staan (gezien op
        # 11 december 15:05, Slaapkamer).
        gestart = False
        for poging in range(3):
            self.lms.play_index(pid, max(0, index))
            if position > 1.0:
                try:
                    self.lms.seek(pid, position)
                except RequestError as exc:
                    LOGGER.warning("Kon niet naar %.1fs zoeken op %s: %s", position, pid, exc)
            self.lms.play(pid)
            if self._wait_for_playback(pid, 5.0):
                gestart = True
                break
            LOGGER.info(
                "Hervatten van %s (%s) loopt nog niet; poging %s opnieuw.",
                player["name"],
                pid,
                poging + 2,
            )

        LOGGER.info(
            "Hervat %s (%s) op index %s, positie %.1fs (gestart=%s).",
            player["name"],
            pid,
            index,
            position,
            gestart,
        )
        return {
            "ok": True,
            "resumed": True,
            "started": gestart,
            "player_id": pid,
            "player_name": player["name"],
            "index": index,
            "position": position,
        }

    def _wait_for_playback(self, player_id: str, seconds: float) -> bool:
        """True als de speler binnen `seconds` echt begint te spelen (tijd loopt)."""
        deadline = time.time() + max(seconds, 1.0)
        vorige: Optional[float] = None
        while time.time() < deadline:
            try:
                status = self.lms.status_brief(player_id)
            except RequestError:
                status = {}
            if str(status.get("mode") or "").lower() == "play":
                tijd = float(status.get("time") or 0.0)
                if vorige is not None and tijd > vorige + 0.2:
                    return True
                vorige = tijd
            else:
                vorige = None
            time.sleep(0.5)
        return False

    def toggle_playlist(
        self,
        playlist_name: Optional[str],
        player_name: Optional[str],
        player_id: Optional[str],
        room: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Één knop, drie standen - puur op de vlag in de sessie.

        - geen sessie        -> playlist starten                (state: playing)
        - sessie, geen vlag  -> stoppen na dit nummer           (state: stopping_after_track)
        - sessie met vlag    -> direct alles stoppen            (state: stopped)

        Er wordt hier niets gemeten of gegokt: de vorige poging keek naar `mode` om
        te raden of de stop al klaar was, en dat maakte de knop onvoorspelbaar
        (2026-12-06: een druk startte een nieuwe lijst terwijl er nog gespeeld
        werd). Zodra het laatste nummer klaar is, ruimt de engine de sessie zelf op
        (timer + onderhoudslus), dus de volgende druk start gewoon weer.

        Met `room` (en zonder speler) bepaalt de engine welke speler van die kamer
        de knop krijgt.
        """
        if room and not (player_name or player_id):
            resolution = self._resolve_zone(room=room)
            player = resolution["player"]
        else:
            player = self.lms.resolve_player(player_name, player_id)
        pid = player["playerid"]
        session = self.state_store.get_session(pid)

        if session is None:
            if not playlist_name:
                raise RequestError(
                    "Er loopt geen playlist op deze speler; geef een playlist mee om te starten.",
                    HTTPStatus.BAD_REQUEST,
                )
            self.start_playlist(playlist_name, player_name, pid)
            return {
                "player_id": pid,
                "player_name": player["name"],
                "playlist": playlist_name,
                "state": "playing",
                "stop_pending": False,
            }

        if session.get("stop_after_track"):
            self.hard_stop(pid, player["name"])
            return {
                "player_id": pid,
                "player_name": player["name"],
                "playlist": session["playlist_name"],
                "state": "stopped",
                "stop_pending": False,
            }

        # Sessie zonder vlag: stop na dit nummer. Speelt er niets meer, dan rondt
        # stop_playlist het meteen af (speler uit, sessie weg).
        result = self.stop_playlist(player_name, pid, "track")
        na_nummer = bool(result.get("after_current_track"))
        return {
            "player_id": pid,
            "player_name": player["name"],
            "playlist": session["playlist_name"],
            "state": "stopping_after_track" if na_nummer else "stopped",
            "stop_pending": na_nummer,
        }

    def _finalize_stop_after_track(self, player_id: str, reason: str) -> None:
        """Rondt "stop na dit nummer" af: stoppen, wachtrij leeg, speler uit, sessie weg.

        Stoppen én de wachtrij leegmaken (niet alleen `power 0`): anders blijft er
        een half-geopende stream achter die LMS bij de volgende start heropent.
        """
        session = self.state_store.get_session(player_id)
        if session is None or not session.get("stop_after_track"):
            return

        with self._session_lock:
            LOGGER.info(
                "Player %s powered off after the last track (%s); the Cast device is released.",
                player_id,
                reason,
            )
            self._release_mid_track(player_id, session.get("player_name"))
            self.state_store.stop_session(player_id)
            self._clear_runtime_state(player_id)

    def _schedule_stop_after_track(self, player_id: str, seconds: float) -> None:
        """Start een waker die het einde van het nummer nauwkeurig afwacht.

        Niet met één timer op `seconds + 1`: dan kan LMS al naar het volgende
        nummer zijn doorgeschoven en hoor je dat nummer heel even (2026-12-06,
        Kantoor). De waker kijkt een paar keer per seconde naar de lichte status
        en rondt af zodra het nummer op zijn einde is.
        """
        timer = threading.Timer(max(seconds - 2.0, 0.0), self._watch_stop_after_track, args=(player_id,))
        timer.daemon = True
        self._stop_after_timers = self._stop_after_timers[-20:] + [timer]
        timer.start()

    def _watch_stop_after_track(self, player_id: str, maximaal_seconden: float = 900.0) -> None:
        start = time.time()
        while time.time() - start < maximaal_seconden:
            session = self.state_store.get_session(player_id)
            if session is None or not session.get("stop_after_track"):
                return

            try:
                status = self.lms.status_brief(player_id)
            except RequestError:
                time.sleep(0.5)
                continue

            mode = str(status.get("mode") or "").lower()
            index = int(status.get("playlist_cur_index") or 0)
            position = float(status.get("time") or 0.0)
            duration = float(status.get("duration") or 0.0)
            verwacht = self._stop_after_index.get(player_id)

            if mode != "play":
                self._finalize_stop_after_track(player_id, f"mode={mode or 'onbekend'}")
                return
            if verwacht is not None and index != verwacht:
                self._finalize_stop_after_track(player_id, "next track started")
                return
            if duration > 0 and position >= duration - 0.4:
                self._finalize_stop_after_track(player_id, "einde van het nummer")
                return

            time.sleep(0.4)

        LOGGER.info(
            "Waker voor stop-na-het-nummer van %s gestopt zonder einde; de onderhoudslus neemt het over.",
            player_id,
        )

    def _stop_after_track_timer(self, player_id: str) -> None:
        """Vangnet: kijk één keer of de stop afgerond kan worden."""
        session = self.state_store.get_session(player_id)
        if session is None or not session.get("stop_after_track"):
            return

        try:
            status = self.lms.status_brief(player_id)
        except RequestError:
            return

        verwacht = self._stop_after_index.get(player_id)
        current = int(status.get("playlist_cur_index") or 0)
        mode = str(status.get("mode") or "").lower()
        if mode != "play" or (verwacht is not None and current != verwacht):
            self._finalize_stop_after_track(player_id, "vangnet")
            return

        self._watch_stop_after_track(player_id)

    def _trim_queue_to_current_track(self, player_id: str, current_index: Optional[int] = None) -> int:
        """Laat alleen het huidige nummer in de wachtrij staan.

        Returns het aantal tracks dat overblijft (0 als er niets speelt).

        We verwijderen van achteren naar voren zodat de huidige index blijft
        kloppen en het lopende nummer ongemoeid blijft.
        """
        if current_index is None:
            try:
                status = self.lms.status_brief(player_id)
            except RequestError:
                return 0
            current_index = int(status.get("playlist_cur_index") or 0)
            total = int(status.get("playlist_tracks") or 0)
        else:
            try:
                total = int(self.lms.status_brief(player_id).get("playlist_tracks") or 0)
            except RequestError:
                total = 0

        if total <= 0:
            return 0

        for position in range(total - 1, current_index, -1):
            try:
                self.lms.delete_track_at_index(player_id, position)
            except RequestError as exc:
                LOGGER.warning(
                    "Kon track %s niet uit de wachtrij van %s verwijderen: %s", position, player_id, exc
                )
                break

        return min(current_index + 1, total)

    def _seconds_left(self, player_id: str) -> Optional[float]:
        """Hoeveel seconden het huidige nummer nog duurt (None = onbekend)."""
        try:
            status = self.lms.status(player_id)
        except RequestError:
            return None

        duration = float(status.get("duration") or 0)
        playback_time = float(status.get("time") or 0)
        if duration <= 0:
            return None
        return max(duration - playback_time, 0.0)

    def _schedule_power_off(self, player_id: str, seconds: float) -> None:
        """Zet de speler uit zodra het huidige nummer klaar is.

        Een power-off laat de bridge het Cast-apparaat direct los, in plaats van
        de vaste 30 seconden idle-timeout.
        """
        timer = threading.Timer(max(seconds, 0.0) + 2.0, self._power_off_when_stopped, args=(player_id, 24))
        timer.daemon = True
        self._power_off_timers = self._power_off_timers[-20:] + [timer]
        timer.start()

    def _power_off_when_stopped(self, player_id: str, attempts: int) -> None:
        try:
            status = self.lms.status(player_id)
        except RequestError:
            status = {}

        if str(status.get("mode") or "").lower() == "stop":
            try:
                self.lms.power_off(player_id)
                LOGGER.info("Player %s powered off after the last track; the Cast device is released.", player_id)
            except RequestError as exc:
                LOGGER.warning("Could not power off %s: %s", player_id, exc)
            return

        if attempts <= 0:
            LOGGER.info("Player %s is still active; not powering it off.", player_id)
            return

        timer = threading.Timer(5.0, self._power_off_when_stopped, args=(player_id, attempts - 1))
        timer.daemon = True
        self._power_off_timers = self._power_off_timers[-20:] + [timer]
        timer.start()


class PlaylistApiHandler(BaseHTTPRequestHandler):
    engine: "PlaylistEngineApp" = None  # type: ignore[assignment]

    def do_GET(self) -> None:
        self._handle_request()

    def do_POST(self) -> None:
        self._handle_request()

    def log_message(self, format: str, *args: Any) -> None:
        LOGGER.info("%s - %s", self.address_string(), format % args)

    def _handle_request(self) -> None:
        try:
            self._check_auth()
            parsed = parse.urlparse(self.path)
            route = parsed.path.rstrip("/") or "/"
            payload = self._read_json_body()
            query = parse.parse_qs(parsed.query)

            if route == "/api/health":
                json_response(self, HTTPStatus.OK, {"ok": True})
                return

            if route == "/api/playlists":
                items = self.engine.config.playlist_payloads()
                json_response(self, HTTPStatus.OK, {"playlists": [item["id"] for item in items], "items": items})
                return

            if route == "/api/players":
                players = self.engine.lms.list_players()
                json_response(
                    self,
                    HTTPStatus.OK,
                    {
                        "players": [
                            {
                                "player_id": player.get("playerid"),
                                "player_name": player.get("name"),
                                "model": player.get("modelname"),
                                "connected": player.get("connected"),
                                "online": int(player.get("connected") if player.get("connected") is not None else 1) != 0,
                                "power": player.get("power"),
                            }
                            for player in players
                        ]
                    },
                )
                return

            if route == "/api/sessions":
                json_response(self, HTTPStatus.OK, {"sessions": self.engine.state_store.list_sessions()})
                return

            if route == "/api/rooms":
                json_response(self, HTTPStatus.OK, {"rooms": self.engine.config.room_payloads()})
                return

            if route == "/api/zone":
                room = self._param(payload, query, "room", required=True)
                json_response(self, HTTPStatus.OK, self.engine.session_manager.zone_state(room))
                return

            if route == "/api/control":
                action = self._param(payload, query, "action", required=True)
                room = self._param(payload, query, "room")
                player_name = self._param(payload, query, "player_name")
                player_id = self._param(payload, query, "player_id")
                value = self._param_int(payload, query, "value")
                delta = self._param_int(payload, query, "delta")
                muted = self._param_bool(payload, query, "mute")
                LOGGER.info(
                    "Control request: action=%s room=%s player_name=%s player_id=%s value=%s delta=%s mute=%s",
                    action,
                    room,
                    player_name,
                    player_id,
                    value,
                    delta,
                    muted,
                )
                result = self.engine.session_manager.control_player(
                    action=action,
                    room=room,
                    player_name=player_name,
                    player_id=player_id,
                    value=value,
                    delta=delta,
                    muted=muted,
                )
                json_response(self, HTTPStatus.OK, result)
                return

            if route in {"/api/state", "/api/player_state"}:
                player_name = self._param(payload, query, "player_name")
                player_id = self._param(payload, query, "player_id")
                room = self._param(payload, query, "room")
                json_response(
                    self,
                    HTTPStatus.OK,
                    self.engine.session_manager.player_state(player_name, player_id, room),
                )
                return

            if route == "/api/playing":
                player_name = self._param(payload, query, "player_name")
                player_id = self._param(payload, query, "player_id")
                room = self._param(payload, query, "room")
                state = self.engine.session_manager.player_state(player_name, player_id, room)
                text_response(self, HTTPStatus.OK, "true" if state.get("playing") else "false")
                return

            if route == "/api/online":
                player_name = self._param(payload, query, "player_name")
                player_id = self._param(payload, query, "player_id")
                room = self._param(payload, query, "room")
                state = self.engine.session_manager.player_state(player_name, player_id, room)
                text_response(self, HTTPStatus.OK, "true" if state.get("online") else "false")
                return

            if route == "/api/start":
                playlist = self._param(payload, query, "playlist", required=True)
                player_name = self._param(payload, query, "player_name")
                player_id = self._param(payload, query, "player_id")
                LOGGER.info("Start request: playlist=%s player_name=%s player_id=%s", playlist, player_name, player_id)
                result = self.engine.session_manager.start_playlist(playlist, player_name, player_id)
                json_response(self, HTTPStatus.OK, result)
                return

            if route == "/api/preview":
                playlist = self._param(payload, query, "playlist", required=True)
                player_name = self._param(payload, query, "player_name")
                player_id = self._param(payload, query, "player_id")
                count = int(self._param(payload, query, "count") or 10)
                result = self.engine.session_manager.preview_playlist(playlist, player_name, player_id, count)
                json_response(self, HTTPStatus.OK, result)
                return

            if route == "/api/stop":
                player_name = self._param(payload, query, "player_name")
                player_id = self._param(payload, query, "player_id")
                when = (self._param(payload, query, "when") or "now").strip().lower()
                LOGGER.info("Stop request: player_name=%s player_id=%s when=%s", player_name, player_id, when)
                result = self.engine.session_manager.stop_playlist(player_name, player_id, when)
                json_response(self, HTTPStatus.OK, result)
                return

            if route == "/api/toggle":
                playlist = self._param(payload, query, "playlist")
                player_name = self._param(payload, query, "player_name")
                player_id = self._param(payload, query, "player_id")
                room = self._param(payload, query, "room")
                LOGGER.info(
                    "Toggle request: playlist=%s player_name=%s player_id=%s room=%s",
                    playlist,
                    player_name,
                    player_id,
                    room,
                )
                result = self.engine.session_manager.toggle_playlist(playlist, player_name, player_id, room)
                json_response(self, HTTPStatus.OK, result)
                return

            if route == "/api/announce":
                track_id = self._param(payload, query, "track_id", required=True)
                player_name = self._param(payload, query, "player_name")
                room = self._param(payload, query, "room")
                immediate = bool(self._param_bool(payload, query, "immediate"))
                LOGGER.info(
                    "Announce request: track_id=%s player_name=%s room=%s immediate=%s",
                    track_id,
                    player_name,
                    room,
                    immediate,
                )
                result = self.engine.session_manager.announce_track(track_id, player_name, room, immediate)
                json_response(self, HTTPStatus.OK, result)
                return

            if route == "/api/resume":
                player_name = self._param(payload, query, "player_name")
                room = self._param(payload, query, "room")
                LOGGER.info("Resume request: player_name=%s room=%s", player_name, room)
                result = self.engine.session_manager.resume_suspended(player_name, None, room)
                json_response(self, HTTPStatus.OK, result)
                return

            raise RequestError(f"Unknown route: {route}", HTTPStatus.NOT_FOUND)
        except RequestError as exc:
            json_response(self, exc.status, {"ok": False, "error": str(exc)})
        except Exception as exc:
            LOGGER.exception("Unhandled request error")
            json_response(self, HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

    def _check_auth(self) -> None:
        token = self.engine.config.api_token
        if not token:
            return

        supplied = self.headers.get("X-API-Key", "")
        if supplied == token:
            return

        parsed = parse.urlparse(self.path)
        query = parse.parse_qs(parsed.query)
        if query.get("token", [""])[0] == token:
            return

        raise RequestError("Unauthorized", HTTPStatus.UNAUTHORIZED)

    def _read_json_body(self) -> Dict[str, Any]:
        content_length = int(self.headers.get("Content-Length") or 0)
        if content_length == 0:
            return {}
        raw = self.rfile.read(content_length)
        return json.loads(raw.decode("utf-8"))

    @staticmethod
    def _param(payload: Dict[str, Any], query: Dict[str, List[str]], key: str, required: bool = False) -> Optional[str]:
        value = payload.get(key)
        if value in (None, ""):
            value = query.get(key, [None])[0]
        if required and value in (None, ""):
            raise RequestError(f"Missing required parameter: {key}")
        return str(value) if value not in (None, "") else None

    @classmethod
    def _param_int(cls, payload: Dict[str, Any], query: Dict[str, List[str]], key: str) -> Optional[int]:
        value = cls._param(payload, query, key)
        if value is None:
            return None
        try:
            return int(round(float(value)))
        except (TypeError, ValueError):
            raise RequestError(f"Parameter {key} must be a number, got: {value}")

    @classmethod
    def _param_bool(cls, payload: Dict[str, Any], query: Dict[str, List[str]], key: str) -> Optional[bool]:
        raw = payload.get(key)
        if raw is None:
            raw = query.get(key, [None])[0]
        if raw is None or raw == "":
            return None
        if isinstance(raw, bool):
            return raw
        text = str(raw).strip().lower()
        if text in {"1", "true", "yes", "on", "aan"}:
            return True
        if text in {"0", "false", "no", "off", "uit"}:
            return False
        raise RequestError(f"Parameter {key} must be true or false, got: {raw}")


class PlaylistEngineApp:
    def __init__(self, config: EngineConfig):
        self.config = config
        self.state_store = StateStore(config.state_db)
        self.lms = LmsClient(config.lms_base_url)
        self.selector = TrackSelector(config, self.state_store)
        self.session_manager = SessionManager(config, self.lms, self.state_store, self.selector)

    def serve_forever(self) -> None:
        handler_class = type("ConfiguredPlaylistApiHandler", (PlaylistApiHandler,), {})
        handler_class.engine = self
        server = ThreadingHTTPServer((self.config.listen_host, self.config.listen_port), handler_class)
        self.session_manager.start_background_loop()
        LOGGER.info("Playlist engine listening on %s:%s", self.config.listen_host, self.config.listen_port)
        try:
            server.serve_forever()
        finally:
            self.session_manager.stop_background_loop()
            server.server_close()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Stable SQL-driven LMS playlist engine")
    parser.add_argument(
        "--config",
        default="playlist_engine_config.example.json",
        help="Path to the engine JSON config file",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        help="Logging level, for example DEBUG or INFO",
    )
    return parser


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    config = EngineConfig.load(Path(args.config).resolve())
    app = PlaylistEngineApp(config)
    app.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())