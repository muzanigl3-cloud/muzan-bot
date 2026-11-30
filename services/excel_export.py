"""Excel export of a tournament (openpyxl). Values are written as plain numbers so the file
looks right in any viewer, including Discord's and phone previews (no uncalculated formulas)."""
from __future__ import annotations

import io
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from services.scoring import build_leaderboard, format_points_table, load_points_table

HEADER_FILL = PatternFill("solid", fgColor="1F2937")
HEADER_FONT = Font(bold=True, color="FFFFFF")
PODIUM_FILLS = {1: "FDE68A", 2: "E5E7EB", 3: "FDBA74"}  # gold / silver / bronze
THIN = Side(style="thin", color="D1D5DB")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _write_table(ws, headers: Sequence[str], rows: Sequence[Sequence[Any]], *, start_row: int = 1) -> None:
    for col, h in enumerate(headers, start=1):
        cell = ws.cell(row=start_row, column=col, value=h)
        cell.fill, cell.font, cell.border = HEADER_FILL, HEADER_FONT, BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for r_off, row in enumerate(rows, start=1):
        for col, value in enumerate(row, start=1):
            cell = ws.cell(row=start_row + r_off, column=col, value=value)
            cell.border = BORDER
            if isinstance(value, (int, float)):
                cell.alignment = Alignment(horizontal="center")
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    if rows:
        ws.auto_filter.ref = (f"A{start_row}:{get_column_letter(len(headers))}"
                              f"{start_row + len(rows)}")
    for col, h in enumerate(headers, start=1):
        longest = max([len(str(h))] + [len(str(r[col - 1])) for r in rows if col - 1 < len(r)])
        ws.column_dimensions[get_column_letter(col)].width = min(max(10, longest + 3), 45)


def build_workbook(
    tournament: Mapping[str, Any],
    teams: Sequence[Mapping[str, Any]],
    results: Sequence[Mapping[str, Any]],
    submissions: Sequence[Mapping[str, Any]] = (),
) -> Workbook:
    wb = Workbook()
    board = build_leaderboard(teams, results)

    # --- Leaderboard
    ws = wb.active
    ws.title = "Leaderboard"
    _write_table(
        ws, ["Rank", "Slot", "Team", "Matches", "Wins", "Placement Pts", "Kill Pts", "Kills", "Total"],
        [[b["rank"], b["slot_no"], b["team_name"], b["matches"], b["wins"],
          b["placement_pts"], b["kill_pts"], b["kills"], b["total"]] for b in board],
    )
    for b in board:
        fill = PODIUM_FILLS.get(b["rank"]) if b["matches"] else None
        if fill:
            for col in range(1, 10):
                ws.cell(row=b["rank"] + 1, column=col).fill = PatternFill("solid", fgColor=fill)
    for row in range(2, len(board) + 2):
        ws.cell(row=row, column=9).font = Font(bold=True)

    # --- Match matrix (team x match -> total points)
    match_nos = sorted({r["match_no"] for r in results})
    matrix: dict[int, dict[int, int]] = {}
    for r in results:
        matrix.setdefault(r["team_id"], {})[r["match_no"]] = r["placement_pts"] + r["kill_pts"]
    wm = wb.create_sheet("Match Matrix")
    _write_table(
        wm, ["Slot", "Team", *[f"M{m}" for m in match_nos], "Total"],
        [[b["slot_no"], b["team_name"], *[matrix.get(b["team_id"], {}).get(m, "") for m in match_nos],
          b["total"]] for b in board],
    )

    # --- Match results (flat, filterable)
    wr = wb.create_sheet("Match Results")
    _write_table(
        wr, ["Match", "Placement", "Slot", "Team", "Kills", "Placement Pts", "Kill Pts", "Total"],
        [[r["match_no"], r["placement"], r["slot_no"], r["team_name"], r["kills"],
          r["placement_pts"], r["kill_pts"], r["placement_pts"] + r["kill_pts"]] for r in results],
    )

    # --- Slot list
    wsl = wb.create_sheet("Slot List")
    played = {r["team_id"] for r in results}
    _write_table(
        wsl, ["Slot", "Team", "Has Results"],
        [[t["slot_no"], t["team_name"], "Yes" if t["id"] in played else "No"] for t in teams],
    )

    # --- Audit trail of admin verification
    if submissions:
        wa = wb.create_sheet("Audit Log")
        _write_table(
            wa, ["Submission", "Match", "Status", "Submitted By (Discord ID)", "Reviewer (Discord ID)",
                 "Submitted At", "Reviewed At", "Reject Reason"],
            [[s["id"], s["match_no"], s["status"], str(s["submitted_by"]), str(s["reviewer_id"] or ""),
              s["created_at"], s["reviewed_at"] or "", s["reject_reason"] or ""] for s in submissions],
        )

    # --- Info
    wi = wb.create_sheet("Info")
    info = [
        ("Tournament", tournament["name"]),
        ("Status", tournament["status"]),
        ("Max teams", tournament["max_teams"]),
        ("Kill points", tournament["kill_points"]),
        ("Placement points", format_points_table(load_points_table(tournament["placement_points"]))),
        ("Matches recorded", len(match_nos)),
        ("Exported (UTC)", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")),
    ]
    for r, (k, v) in enumerate(info, start=1):
        wi.cell(row=r, column=1, value=k).font = Font(bold=True)
        wi.cell(row=r, column=2, value=v)
    wi.column_dimensions["A"].width = 20
    wi.column_dimensions["B"].width = 60
    return wb


def workbook_bytes(*args: Any, **kwargs: Any) -> bytes:
    buf = io.BytesIO()
    build_workbook(*args, **kwargs).save(buf)
    return buf.getvalue()
