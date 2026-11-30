"""Points tables and leaderboard aggregation (pure functions, no I/O)."""
from __future__ import annotations

import json
import re
from typing import Any, Iterable, Mapping


def load_points_table(raw: str | Mapping[Any, Any]) -> dict[int, int]:
    data = json.loads(raw) if isinstance(raw, str) else raw
    return {int(k): int(v) for k, v in data.items()}


def parse_points_table(text: str) -> dict[int, int]:
    """Accepts '1=15, 2=12, 3=10' or a positional list '15,12,10,8,6,4,2,1'."""
    parts = [p for p in re.split(r"[,\n;]+", text.strip()) if p.strip()]
    if not parts:
        raise ValueError("Points table is empty.")
    table: dict[int, int] = {}
    for idx, part in enumerate(parts, start=1):
        if "=" in part or ":" in part:
            rank_s, pts_s = re.split(r"[=:]", part, maxsplit=1)
        else:
            rank_s, pts_s = str(idx), part
        try:
            rank, pts = int(rank_s.strip()), int(pts_s.strip())
        except ValueError as exc:
            raise ValueError(f"Can't read '{part.strip()}'. Use e.g. 1=15,2=12 or 15,12,10.") from exc
        if rank < 1 or pts < 0:
            raise ValueError("Ranks must be >= 1 and points >= 0.")
        if rank in table:
            raise ValueError(f"Rank {rank} appears twice.")
        table[rank] = pts
    return dict(sorted(table.items()))


def format_points_table(table: Mapping[int, int]) -> str:
    return ", ".join(f"#{r}={p}" for r, p in sorted(table.items()))


def points_for(rank: int, kills: int, table: Mapping[int, int], kill_points: int) -> tuple[int, int]:
    """Return (placement_pts, kill_pts). Ranks missing from the table score 0."""
    return int(table.get(rank, 0)), int(kills) * int(kill_points)


def build_leaderboard(teams: Iterable[Mapping[str, Any]], results: Iterable[Mapping[str, Any]]) -> list[dict]:
    """Aggregate match results into ranked standings.

    Tie-break order: total points, chicken dinners (#1 finishes), placement points, kills, slot.
    Teams with no results are still listed (with zeros) so the table matches the slot list.
    """
    board: dict[int, dict] = {}
    for t in teams:
        board[t["id"]] = {
            "team_id": t["id"], "slot_no": t["slot_no"], "team_name": t["team_name"],
            "matches": 0, "wins": 0, "placement_pts": 0, "kill_pts": 0, "kills": 0, "total": 0,
        }
    for r in results:
        row = board.get(r["team_id"])
        if row is None:
            continue
        row["matches"] += 1
        row["wins"] += 1 if r["placement"] == 1 else 0
        row["placement_pts"] += r["placement_pts"]
        row["kill_pts"] += r["kill_pts"]
        row["kills"] += r["kills"]
        row["total"] += r["placement_pts"] + r["kill_pts"]

    ordered = sorted(
        board.values(),
        key=lambda x: (-x["total"], -x["wins"], -x["placement_pts"], -x["kills"], x["slot_no"]),
    )
    for pos, row in enumerate(ordered, start=1):
        row["rank"] = pos
    return ordered
