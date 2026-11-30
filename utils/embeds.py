"""Embed / text builders shared by cogs and views."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

import discord

COLORS = {
    "pending": discord.Color.orange(),
    "approved": discord.Color.green(),
    "rejected": discord.Color.red(),
    "info": discord.Color.blurple(),
}
STATUS_LABEL = {"pending": "⏳ Pending review", "approved": "✅ Approved", "rejected": "❌ Rejected"}


def submission_filename(submission_id: int) -> str:
    return f"submission_{submission_id}.jpg"


def format_rows_table(rows: Sequence[Mapping[str, Any]]) -> str:
    """Monospace table of parsed rows, ordered by rank. ⚠ marks rows needing attention."""
    def sort_key(r: Mapping[str, Any]):
        return (r.get("rank") is None, r.get("rank") or 0)

    lines = ["RK  KL  SLOT  TEAM"]
    for r in sorted(rows, key=sort_key):
        rank = f"{r['rank']:>2}" if r.get("rank") is not None else " ?"
        kills = f"{r['kills']:>2}" if r.get("kills") is not None else " ?"
        if r.get("team_id") is not None:
            slot, name, flag = f"{r['slot_no']:>4}", r["team_name"], ""
            if r.get("score", 1.0) < 0.95 or r.get("confidence", 1.0) < 0.6:
                flag = " ⚠"
        else:
            slot, name, flag = "  ??", f"{r.get('raw_name') or '?'}", " ⚠ unmatched"
        lines.append(f"{rank}  {kills}  {slot}  {name[:24]}{flag}")
    return "```\n" + "\n".join(lines) + "\n```"


def review_embed(
    sub: Mapping[str, Any], tournament: Mapping[str, Any], rows: Sequence[Mapping[str, Any]],
    *, errors: Sequence[str] = (), warnings: Sequence[str] = (), reviewer_id: int | None = None,
) -> discord.Embed:
    status = sub["status"]
    embed = discord.Embed(
        title=f"Submission #{sub['id']} · Match {sub['match_no']}",
        description=format_rows_table(rows)[:4000],
        color=COLORS[status],
    )
    embed.set_author(name=tournament["name"])
    embed.add_field(name="Status", value=STATUS_LABEL[status], inline=True)
    embed.add_field(name="Submitted by", value=f"<@{sub['submitted_by']}>", inline=True)
    if reviewer_id or sub["reviewer_id"]:
        embed.add_field(name="Reviewed by", value=f"<@{reviewer_id or sub['reviewer_id']}>", inline=True)
    if status == "rejected" and sub["reject_reason"]:
        embed.add_field(name="Reason", value=sub["reject_reason"][:1000], inline=False)
    if status == "pending":
        if errors:
            embed.add_field(name="🚫 Fix before approving",
                            value="\n".join(f"• {e}" for e in errors)[:1000], inline=False)
        if warnings:
            embed.add_field(name="⚠️ Check",
                            value="\n".join(f"• {w}" for w in warnings)[:1000], inline=False)
        embed.set_footer(text="Compare the table with the screenshot, then Approve, Edit or Reject.")
    embed.set_image(url=f"attachment://{submission_filename(sub['id'])}")
    return embed


def leaderboard_embed(
    tournament: Mapping[str, Any], board: Sequence[Mapping[str, Any]], *, limit: int = 25,
    matches_played: int = 0,
) -> discord.Embed:
    lines = ["POS  TEAM                    M  W  KILLS  PTS"]
    for b in board[:limit]:
        lines.append(f"{b['rank']:>3}  {b['team_name'][:22]:<22} {b['matches']:>2} {b['wins']:>2} "
                     f"{b['kills']:>5} {b['total']:>4}")
    embed = discord.Embed(
        title=f"🏆 {tournament['name']} — Standings",
        description="```\n" + "\n".join(lines) + "\n```" if board else "No teams registered yet.",
        color=COLORS["info"],
    )
    embed.set_footer(text=f"{matches_played} match(es) recorded · tie-break: wins → placement pts → kills")
    return embed


def slot_list_text(teams: Sequence[Mapping[str, Any]]) -> str:
    if not teams:
        return "_No teams registered yet._"
    return "```\n" + "\n".join(f"{t['slot_no']:>3}  {t['team_name']}" for t in teams) + "\n```"
