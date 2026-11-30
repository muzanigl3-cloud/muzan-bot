"""SQLite persistence layer (stdlib only).

All queries run in a worker thread behind a single lock so the event loop is never
blocked and multi-statement operations (e.g. approving a submission) are atomic.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable, Iterable, TypeVar

T = TypeVar("T")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tournaments (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id          INTEGER NOT NULL,
    name              TEXT    NOT NULL,
    max_teams         INTEGER NOT NULL DEFAULT 25,
    kill_points       INTEGER NOT NULL DEFAULT 1,
    placement_points  TEXT    NOT NULL,
    review_channel_id INTEGER,
    results_channel_id INTEGER,
    leaderboard_message_id INTEGER,
    status            TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
    is_active         INTEGER NOT NULL DEFAULT 1,
    created_by        INTEGER,
    created_at        TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_tournaments_guild ON tournaments(guild_id, is_active);

CREATE TABLE IF NOT EXISTS teams (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    slot_no       INTEGER NOT NULL,
    team_name     TEXT    NOT NULL COLLATE NOCASE,
    UNIQUE (tournament_id, slot_no),
    UNIQUE (tournament_id, team_name)
);

CREATE TABLE IF NOT EXISTS submissions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    tournament_id     INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    match_no          INTEGER NOT NULL,
    submitted_by      INTEGER NOT NULL,
    image_sha256      TEXT    NOT NULL,
    image_dhash       TEXT    NOT NULL,
    image_path        TEXT,
    rows_json         TEXT    NOT NULL,
    notes             TEXT,
    status            TEXT    NOT NULL DEFAULT 'pending'
                              CHECK (status IN ('pending','approved','rejected')),
    reviewer_id       INTEGER,
    reviewed_at       TEXT,
    reject_reason     TEXT,
    review_channel_id INTEGER,
    review_message_id INTEGER,
    created_at        TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_sub_message ON submissions(review_message_id);
CREATE INDEX IF NOT EXISTS idx_sub_lookup ON submissions(tournament_id, match_no, status);

CREATE TABLE IF NOT EXISTS match_results (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    tournament_id  INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    match_no       INTEGER NOT NULL,
    team_id        INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    placement      INTEGER NOT NULL,
    kills          INTEGER NOT NULL,
    placement_pts  INTEGER NOT NULL,
    kill_pts       INTEGER NOT NULL,
    submission_id  INTEGER REFERENCES submissions(id) ON DELETE SET NULL,
    UNIQUE (tournament_id, match_no, team_id)
);
"""

_TOURNAMENT_FIELDS = {
    "name", "max_teams", "kill_points", "placement_points",
    "review_channel_id", "results_channel_id", "leaderboard_message_id", "status",
}


class DatabaseError(ValueError):
    """Raised for expected, user-explainable problems (duplicates, missing rows...)."""


def hamming_hex(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ plumbing
    def connect(self) -> None:
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    async def _call(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        def run() -> T:
            assert self._conn is not None, "Database.connect() was not called"
            with self._lock:
                try:
                    result = fn(self._conn)
                    self._conn.commit()
                    return result
                except BaseException:
                    self._conn.rollback()
                    raise

        return await asyncio.to_thread(run)

    # --------------------------------------------------------------- tournaments
    async def create_tournament(
        self, *, guild_id: int, name: str, max_teams: int, kill_points: int,
        placement_points: dict[int, int], review_channel_id: int | None,
        results_channel_id: int | None, created_by: int | None,
    ) -> int:
        def fn(c: sqlite3.Connection) -> int:
            c.execute("UPDATE tournaments SET is_active = 0 WHERE guild_id = ?", (guild_id,))
            cur = c.execute(
                """INSERT INTO tournaments
                   (guild_id, name, max_teams, kill_points, placement_points,
                    review_channel_id, results_channel_id, created_by)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (guild_id, name, max_teams, kill_points,
                 json.dumps({str(k): v for k, v in placement_points.items()}),
                 review_channel_id, results_channel_id, created_by),
            )
            return int(cur.lastrowid)

        return await self._call(fn)

    async def get_active_tournament(self, guild_id: int) -> sqlite3.Row | None:
        return await self._call(lambda c: c.execute(
            "SELECT * FROM tournaments WHERE guild_id = ? AND is_active = 1 "
            "ORDER BY id DESC LIMIT 1", (guild_id,)).fetchone())

    async def get_tournament(self, tournament_id: int) -> sqlite3.Row | None:
        return await self._call(lambda c: c.execute(
            "SELECT * FROM tournaments WHERE id = ?", (tournament_id,)).fetchone())

    async def update_tournament(self, tournament_id: int, **fields: Any) -> None:
        bad = set(fields) - _TOURNAMENT_FIELDS
        if bad:
            raise ValueError(f"Unknown tournament fields: {sorted(bad)}")
        if "placement_points" in fields and isinstance(fields["placement_points"], dict):
            fields["placement_points"] = json.dumps(
                {str(k): v for k, v in fields["placement_points"].items()})
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self._call(lambda c: c.execute(
            f"UPDATE tournaments SET {sets} WHERE id = ?", (*fields.values(), tournament_id)))

    # --------------------------------------------------------------------- teams
    async def list_teams(self, tournament_id: int) -> list[sqlite3.Row]:
        return await self._call(lambda c: c.execute(
            "SELECT * FROM teams WHERE tournament_id = ? ORDER BY slot_no",
            (tournament_id,)).fetchall())

    async def add_team(self, tournament_id: int, slot_no: int, team_name: str) -> int:
        def fn(c: sqlite3.Connection) -> int:
            try:
                cur = c.execute(
                    "INSERT INTO teams (tournament_id, slot_no, team_name) VALUES (?,?,?)",
                    (tournament_id, slot_no, team_name))
            except sqlite3.IntegrityError as exc:
                raise DatabaseError(
                    f"Slot {slot_no} is taken or the name '{team_name}' already exists.") from exc
            return int(cur.lastrowid)

        return await self._call(fn)

    async def remove_team(self, tournament_id: int, slot_no: int) -> bool:
        def fn(c: sqlite3.Connection) -> bool:
            row = c.execute("SELECT id FROM teams WHERE tournament_id=? AND slot_no=?",
                            (tournament_id, slot_no)).fetchone()
            if not row:
                return False
            if c.execute("SELECT 1 FROM match_results WHERE team_id=? LIMIT 1",
                         (row["id"],)).fetchone():
                raise DatabaseError("That team already has recorded results; remove them first.")
            c.execute("DELETE FROM teams WHERE id = ?", (row["id"],))
            return True

        return await self._call(fn)

    async def clear_teams(self, tournament_id: int) -> int:
        def fn(c: sqlite3.Connection) -> int:
            if c.execute("SELECT 1 FROM match_results WHERE tournament_id=? LIMIT 1",
                         (tournament_id,)).fetchone():
                raise DatabaseError("Results already exist; the slot list can't be cleared.")
            return c.execute("DELETE FROM teams WHERE tournament_id = ?",
                             (tournament_id,)).rowcount

        return await self._call(fn)

    async def upsert_slots(
        self, tournament_id: int, entries: Iterable[tuple[int, str]]
    ) -> tuple[list[tuple[int, str]], list[tuple[int, str, str]]]:
        """Insert or rename slots. Returns (applied, skipped-with-reason)."""
        entries = list(entries)

        def fn(c: sqlite3.Connection):
            applied: list[tuple[int, str]] = []
            skipped: list[tuple[int, str, str]] = []
            for slot_no, name in entries:
                try:
                    c.execute(
                        """INSERT INTO teams (tournament_id, slot_no, team_name) VALUES (?,?,?)
                           ON CONFLICT(tournament_id, slot_no)
                           DO UPDATE SET team_name = excluded.team_name""",
                        (tournament_id, slot_no, name))
                    applied.append((slot_no, name))
                except sqlite3.IntegrityError:
                    skipped.append((slot_no, name, "name already used by another slot"))
            return applied, skipped

        return await self._call(fn)

    # --------------------------------------------------------------- submissions
    async def create_submission(
        self, *, tournament_id: int, match_no: int, submitted_by: int, image_sha256: str,
        image_dhash: str, rows: list[dict], notes: str = "",
    ) -> int:
        return await self._call(lambda c: int(c.execute(
            """INSERT INTO submissions
               (tournament_id, match_no, submitted_by, image_sha256, image_dhash, rows_json, notes)
               VALUES (?,?,?,?,?,?,?)""",
            (tournament_id, match_no, submitted_by, image_sha256, image_dhash,
             json.dumps(rows), notes)).lastrowid))

    async def set_submission_image(self, submission_id: int, image_path: str) -> None:
        await self._call(lambda c: c.execute(
            "UPDATE submissions SET image_path=? WHERE id=?", (image_path, submission_id)))

    async def set_review_message(self, submission_id: int, channel_id: int, message_id: int) -> None:
        await self._call(lambda c: c.execute(
            "UPDATE submissions SET review_channel_id=?, review_message_id=? WHERE id=?",
            (channel_id, message_id, submission_id)))

    async def delete_submission(self, submission_id: int) -> None:
        await self._call(lambda c: c.execute("DELETE FROM submissions WHERE id=?", (submission_id,)))

    async def get_submission(self, submission_id: int) -> sqlite3.Row | None:
        return await self._call(lambda c: c.execute(
            "SELECT * FROM submissions WHERE id=?", (submission_id,)).fetchone())

    async def get_submission_by_message(self, message_id: int) -> sqlite3.Row | None:
        return await self._call(lambda c: c.execute(
            "SELECT * FROM submissions WHERE review_message_id=?", (message_id,)).fetchone())

    async def list_submissions(self, tournament_id: int, status: str | None = None) -> list[sqlite3.Row]:
        def fn(c: sqlite3.Connection):
            sql = "SELECT * FROM submissions WHERE tournament_id=?"
            params: list[Any] = [tournament_id]
            if status:
                sql += " AND status=?"
                params.append(status)
            return c.execute(sql + " ORDER BY id", params).fetchall()

        return await self._call(fn)

    async def update_rows(self, submission_id: int, rows: list[dict]) -> None:
        await self._call(lambda c: c.execute(
            "UPDATE submissions SET rows_json=? WHERE id=? AND status='pending'",
            (json.dumps(rows), submission_id)))

    async def find_duplicate(
        self, tournament_id: int, sha256: str, dhash: str, max_distance: int
    ) -> sqlite3.Row | None:
        """Return an existing non-rejected submission with the same (or near-identical) image."""
        def fn(c: sqlite3.Connection):
            rows = c.execute(
                "SELECT * FROM submissions WHERE tournament_id=? AND status != 'rejected'",
                (tournament_id,)).fetchall()
            for row in rows:
                if row["image_sha256"] == sha256:
                    return row
                if hamming_hex(row["image_dhash"], dhash) <= max_distance:
                    return row
            return None

        return await self._call(fn)

    async def reject_submission(self, submission_id: int, reviewer_id: int, reason: str) -> bool:
        return await self._call(lambda c: c.execute(
            """UPDATE submissions SET status='rejected', reviewer_id=?, reject_reason=?,
               reviewed_at=datetime('now') WHERE id=? AND status='pending'""",
            (reviewer_id, reason or None, submission_id)).rowcount > 0)

    async def approve_submission(
        self, submission_id: int, reviewer_id: int, results: list[dict]
    ) -> int:
        """Atomically store verified rows. Returns how many existing rows were overwritten."""
        def fn(c: sqlite3.Connection) -> int:
            sub = c.execute("SELECT * FROM submissions WHERE id=?", (submission_id,)).fetchone()
            if not sub or sub["status"] != "pending":
                raise DatabaseError("This submission is no longer pending.")
            overwritten = 0
            for r in results:
                if c.execute(
                    "SELECT 1 FROM match_results WHERE tournament_id=? AND match_no=? AND team_id=?",
                    (sub["tournament_id"], sub["match_no"], r["team_id"])).fetchone():
                    overwritten += 1
                c.execute(
                    """INSERT INTO match_results
                       (tournament_id, match_no, team_id, placement, kills,
                        placement_pts, kill_pts, submission_id)
                       VALUES (?,?,?,?,?,?,?,?)
                       ON CONFLICT(tournament_id, match_no, team_id) DO UPDATE SET
                         placement=excluded.placement, kills=excluded.kills,
                         placement_pts=excluded.placement_pts, kill_pts=excluded.kill_pts,
                         submission_id=excluded.submission_id""",
                    (sub["tournament_id"], sub["match_no"], r["team_id"], r["placement"],
                     r["kills"], r["placement_pts"], r["kill_pts"], submission_id))
            c.execute(
                """UPDATE submissions SET status='approved', reviewer_id=?,
                   reviewed_at=datetime('now') WHERE id=?""", (reviewer_id, submission_id))
            return overwritten

        return await self._call(fn)

    # ------------------------------------------------------------------- results
    async def list_results(self, tournament_id: int, match_no: int | None = None) -> list[sqlite3.Row]:
        def fn(c: sqlite3.Connection):
            sql = """SELECT r.*, t.slot_no, t.team_name FROM match_results r
                     JOIN teams t ON t.id = r.team_id WHERE r.tournament_id = ?"""
            params: list[Any] = [tournament_id]
            if match_no is not None:
                sql += " AND r.match_no = ?"
                params.append(match_no)
            return c.execute(sql + " ORDER BY r.match_no, r.placement", params).fetchall()

        return await self._call(fn)

    async def delete_result(self, tournament_id: int, match_no: int, slot_no: int) -> bool:
        return await self._call(lambda c: c.execute(
            """DELETE FROM match_results WHERE tournament_id=? AND match_no=? AND team_id =
               (SELECT id FROM teams WHERE tournament_id=? AND slot_no=?)""",
            (tournament_id, match_no, tournament_id, slot_no)).rowcount > 0)

    async def match_status(self, tournament_id: int) -> list[sqlite3.Row]:
        """Per match: teams recorded, pending and rejected submission counts."""
        return await self._call(lambda c: c.execute(
            """SELECT m.match_no,
                      (SELECT COUNT(*) FROM match_results r
                        WHERE r.tournament_id=m.tid AND r.match_no=m.match_no) AS teams_recorded,
                      (SELECT COUNT(*) FROM submissions s WHERE s.tournament_id=m.tid
                        AND s.match_no=m.match_no AND s.status='pending')  AS pending,
                      (SELECT COUNT(*) FROM submissions s WHERE s.tournament_id=m.tid
                        AND s.match_no=m.match_no AND s.status='rejected') AS rejected
               FROM (SELECT ? AS tid, match_no FROM match_results WHERE tournament_id=?
                     UNION SELECT ?, match_no FROM submissions WHERE tournament_id=?) m
               ORDER BY m.match_no""",
            (tournament_id, tournament_id, tournament_id, tournament_id)).fetchall())
