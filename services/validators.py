"""Sanity checks on a parsed result sheet before an admin can approve it."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

MAX_PLAUSIBLE_TOTAL_KILLS = 99  # 100 players -> at most 99 eliminations in a classic match


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)    # block approval
    warnings: list[str] = field(default_factory=list)  # admin should look, but can approve

    @property
    def ok(self) -> bool:
        return not self.errors


def validate_rows(
    rows: Sequence[Mapping[str, Any]], *, max_teams: int, registered_teams: int,
    low_confidence: float = 0.6,
) -> Report:
    rep = Report()
    if not rows:
        rep.errors.append("No rows to record.")
        return rep

    unmatched = [r for r in rows if r.get("team_id") is None]
    if unmatched:
        names = ", ".join(f"'{r.get('raw_name') or '?'}'" for r in unmatched[:5])
        more = f" (+{len(unmatched) - 5} more)" if len(unmatched) > 5 else ""
        rep.errors.append(f"{len(unmatched)} row(s) not matched to a slot: {names}{more}. "
                          "Use ✏️ Edit to assign a slot or delete the line.")

    for team_id, n in Counter(r["team_id"] for r in rows if r.get("team_id") is not None).items():
        if n > 1:
            rep.errors.append(f"A team appears {n} times in this sheet.")
            break

    ranks = [r.get("rank") for r in rows]
    if any(rk is None or rk < 1 or rk > max_teams for rk in ranks):
        rep.errors.append(f"Every rank must be a number between 1 and {max_teams}.")
    else:
        dupes = sorted(rk for rk, n in Counter(ranks).items() if n > 1)
        if dupes:
            rep.errors.append("Duplicate rank(s): " + ", ".join(f"#{d}" for d in dupes) + ".")

    if any(r.get("kills") is None or r["kills"] < 0 for r in rows):
        rep.errors.append("Every row needs a kills value of 0 or more.")
    else:
        total = sum(r["kills"] for r in rows)
        if total > MAX_PLAUSIBLE_TOTAL_KILLS:
            rep.warnings.append(f"Total kills = {total}, which is more than a 100-player match allows.")

    low = [r for r in rows if r.get("confidence", 1.0) < low_confidence]
    if low:
        rep.warnings.append(f"{len(low)} row(s) were read with low confidence; double-check against the image.")

    fuzzy = [r for r in rows if r.get("team_id") is not None and r.get("score", 1.0) < 0.95]
    if fuzzy:
        rep.warnings.append(f"{len(fuzzy)} team name(s) were fuzzy-matched; verify the slot numbers.")

    if len(rows) < registered_teams:
        rep.warnings.append(f"Sheet covers {len(rows)} of {registered_teams} registered teams "
                            "(fine if the scoreboard is split across screenshots).")
    return rep


def find_rank_conflicts(
    existing: Sequence[Mapping[str, Any]], new_rows: Sequence[Mapping[str, Any]]
) -> list[str]:
    """Placements already held by a *different* team in the same match.

    `existing` are approved match_results rows for the match; rows for teams that this
    submission is about to overwrite are ignored because they are being replaced.
    """
    replacing = {r["team_id"] for r in new_rows}
    held = {e["placement"]: e for e in existing if e["team_id"] not in replacing}
    conflicts = []
    for r in new_rows:
        other = held.get(r["rank"])
        if other is not None:
            conflicts.append(
                f"Rank #{r['rank']} is already recorded for slot {other['slot_no']} "
                f"({other['team_name']}) in this match.")
    return conflicts
