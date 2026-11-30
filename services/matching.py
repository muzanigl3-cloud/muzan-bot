"""Fuzzy matching of OCR'd team names to the registered slot list."""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Mapping, Sequence

# Characters OCR/vision models commonly confuse; folded identically on both sides.
_CONFUSABLE = str.maketrans({"0": "o", "1": "l", "i": "l", "5": "s", "$": "s", "8": "b"})


def normalize(name: str) -> str:
    s = unicodedata.normalize("NFKC", name or "").casefold()
    s = re.sub(r"[\W_]+", "", s)
    return s.translate(_CONFUSABLE)


def similarity(a: str, b: str) -> float:
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ratio = SequenceMatcher(None, na, nb).ratio()
    # Clan tags / prefixes: "TSM Reaper" vs "Reaper" -> treat containment as a strong match.
    shorter, longer = sorted((na, nb), key=len)
    if len(shorter) >= 3 and shorter in longer:
        ratio = max(ratio, 0.9)
    return ratio


def match_team(
    raw_name: str, teams: Sequence[Mapping[str, Any]], threshold: float = 0.78, margin: float = 0.05
) -> tuple[Mapping[str, Any] | None, float]:
    """Best team for raw_name, or (None, best_score) if below threshold or ambiguous."""
    scored = sorted(((similarity(raw_name, t["team_name"]), t) for t in teams),
                    key=lambda x: x[0], reverse=True)
    if not scored:
        return None, 0.0
    best_score, best = scored[0]
    if best_score < threshold:
        return None, best_score
    if len(scored) > 1 and best_score < 1.0 and best_score - scored[1][0] < margin:
        return None, best_score  # two registered teams look equally likely -> let a human decide
    return best, best_score


def match_rows(
    rows: Sequence[Mapping[str, Any]], teams: Sequence[Mapping[str, Any]], threshold: float = 0.78
) -> list[dict]:
    """Attach team info to parsed rows. A team can be claimed by only one row per sheet."""
    out: list[dict] = []
    candidates: list[tuple[float, int, Mapping[str, Any]]] = []
    for idx, row in enumerate(rows):
        team, score = match_team(row.get("team_name") or "", teams, threshold)
        out.append({
            "rank": row.get("rank"), "kills": row.get("kills"),
            "raw_name": (row.get("team_name") or "").strip(),
            "confidence": float(row.get("confidence", 0.5)),
            "team_id": None, "slot_no": None, "team_name": None, "score": round(score, 3),
        })
        if team is not None:
            candidates.append((score, idx, team))

    claimed: set[int] = set()
    for score, idx, team in sorted(candidates, key=lambda x: -x[0]):
        if team["id"] in claimed:
            continue  # lower-scoring duplicate stays unmatched for admin review
        claimed.add(team["id"])
        out[idx].update(team_id=team["id"], slot_no=team["slot_no"], team_name=team["team_name"])
    return out


def parse_edit_text(
    text: str, teams: Sequence[Mapping[str, Any]], threshold: float = 0.78
) -> tuple[list[dict], list[str]]:
    """Parse the admin's edited table: one 'rank | kills | slot | name' per line.

    `slot` is a registered slot number (forces the team) or '?' to fuzzy-match `name`.
    Returns (rows, problems). Deleting a line removes that row.
    """
    by_slot = {t["slot_no"]: t for t in teams}
    rows: list[dict] = []
    problems: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 3:
            problems.append(f"Line {lineno}: expected 'rank | kills | slot | name'.")
            continue
        try:
            rank, kills = int(parts[0].lstrip("#")), int(parts[1])
        except ValueError:
            problems.append(f"Line {lineno}: rank and kills must be whole numbers.")
            continue
        slot_s = parts[2].lstrip("#").strip()
        name = parts[3] if len(parts) > 3 else ""
        row = {"rank": rank, "kills": kills, "raw_name": name, "confidence": 1.0,
               "team_id": None, "slot_no": None, "team_name": None, "score": 0.0}
        if slot_s and slot_s != "?":
            if not slot_s.isdigit() or int(slot_s) not in by_slot:
                problems.append(f"Line {lineno}: slot '{slot_s}' is not in the slot list.")
                continue
            t = by_slot[int(slot_s)]
            row.update(team_id=t["id"], slot_no=t["slot_no"], team_name=t["team_name"], score=1.0)
        else:
            team, score = match_team(name, teams, threshold)
            row["score"] = round(score, 3)
            if team is not None:
                row.update(team_id=team["id"], slot_no=team["slot_no"], team_name=team["team_name"])
        rows.append(row)
    return rows, problems


def rows_to_edit_text(rows: Sequence[Mapping[str, Any]]) -> str:
    lines = []
    for r in rows:
        slot = r["slot_no"] if r.get("slot_no") is not None else "?"
        name = r.get("raw_name") or r.get("team_name") or ""
        rank = r["rank"] if r.get("rank") is not None else 0
        kills = r["kills"] if r.get("kills") is not None else 0
        lines.append(f"{rank} | {kills} | {slot} | {name}")
    return "\n".join(lines)
