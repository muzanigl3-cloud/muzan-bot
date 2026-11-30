"""Admin verification UI: a persistent Approve / Edit / Reject view on each review message.

The view is stateless: the submission is looked up from the review message's ID, so the
buttons keep working after a bot restart (the view is re-registered in `setup_hook`).
"""
from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import discord

from services.matching import parse_edit_text, rows_to_edit_text
from services.scoring import load_points_table, points_for
from services.validators import Report, find_rank_conflicts, validate_rows
from utils.checks import is_admin
from utils.embeds import review_embed

if TYPE_CHECKING:  # pragma: no cover
    from bot import BGMIBot

log = logging.getLogger(__name__)


@dataclass
class ReviewState:
    sub: sqlite3.Row
    tournament: sqlite3.Row
    rows: list[dict]
    report: Report
    embed: discord.Embed


async def load_review(bot: "BGMIBot", submission_id: int) -> ReviewState | None:
    sub = await bot.db.get_submission(submission_id)
    if sub is None:
        return None
    t = await bot.db.get_tournament(sub["tournament_id"])
    teams = await bot.db.list_teams(t["id"])
    rows: list[dict] = json.loads(sub["rows_json"])
    report = validate_rows(rows, max_teams=t["max_teams"], registered_teams=len(teams),
                           low_confidence=bot.settings.low_confidence)
    if sub["status"] == "pending":
        existing = await bot.db.list_results(t["id"], sub["match_no"])
        report.errors.extend(find_rank_conflicts(existing, rows))
    embed = review_embed(sub, t, rows, errors=report.errors, warnings=report.warnings)
    return ReviewState(sub, t, rows, report, embed)


async def _edit_review_message(interaction: discord.Interaction, sub: sqlite3.Row, **kwargs: Any) -> None:
    """Edit the review message from a modal submit (where `edit_message` isn't guaranteed)."""
    message = interaction.message
    if message is None and interaction.channel is not None:
        message = interaction.channel.get_partial_message(sub["review_message_id"])  # type: ignore[union-attr]
    if message is not None:
        await message.edit(**kwargs)


class EditRowsModal(discord.ui.Modal, title="Edit parsed rows"):
    def __init__(self, bot: "BGMIBot", state: ReviewState):
        super().__init__(timeout=900)
        self.bot = bot
        self.sub_id = state.sub["id"]
        self.rows_text = discord.ui.TextInput(
            label="rank | kills | slot | name   (1 line per team)",
            style=discord.TextStyle.paragraph, required=True, max_length=4000,
            default=rows_to_edit_text(state.rows)[:4000],
            placeholder="3 | 5 | 12 | TeamName      (slot '?' = auto-match by name; delete a line to drop it)",
        )
        self.add_item(self.rows_text)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bot = self.bot
        sub = await bot.db.get_submission(self.sub_id)
        if sub is None or sub["status"] != "pending":
            await interaction.response.send_message("This submission is no longer pending.", ephemeral=True)
            return
        teams = await bot.db.list_teams(sub["tournament_id"])
        rows, problems = parse_edit_text(self.rows_text.value, teams, bot.settings.match_threshold)
        if problems:
            await interaction.response.send_message(
                "Couldn't apply your edit:\n" + "\n".join(f"• {p}" for p in problems[:10]), ephemeral=True)
            return
        if not rows:
            await interaction.response.send_message(
                "A submission needs at least one row. Use **Reject** to discard it.", ephemeral=True)
            return
        await bot.db.update_rows(self.sub_id, rows)
        state = await load_review(bot, self.sub_id)
        await interaction.response.defer()
        assert state is not None
        await _edit_review_message(interaction, state.sub, embed=state.embed)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("EditRowsModal failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Something went wrong applying that edit.", ephemeral=True)


class RejectModal(discord.ui.Modal, title="Reject submission"):
    def __init__(self, bot: "BGMIBot", submission_id: int):
        super().__init__(timeout=300)
        self.bot = bot
        self.sub_id = submission_id
        self.reason = discord.ui.TextInput(
            label="Reason (sent to the submitter)", style=discord.TextStyle.paragraph,
            required=False, max_length=500, placeholder="e.g. Screenshot is cropped / wrong match")
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bot = self.bot
        reason = self.reason.value.strip()
        if not await bot.db.reject_submission(self.sub_id, interaction.user.id, reason):
            await interaction.response.send_message("This submission is no longer pending.", ephemeral=True)
            return
        state = await load_review(bot, self.sub_id)
        assert state is not None
        await interaction.response.defer()
        await _edit_review_message(interaction, state.sub, embed=state.embed, view=None)
        try:  # best-effort DM; users may have DMs closed
            user = await bot.fetch_user(state.sub["submitted_by"])
            await user.send(
                f"Your result submission #{self.sub_id} (match {state.sub['match_no']}, "
                f"**{state.tournament['name']}**) was rejected."
                + (f"\nReason: {reason}" if reason else "") + "\nPlease resubmit a clear, uncropped screenshot.")
        except discord.HTTPException:
            pass


class ReviewView(discord.ui.View):
    def __init__(self, bot: "BGMIBot"):
        super().__init__(timeout=None)
        self.bot = bot

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if is_admin(interaction):
            return True
        await interaction.response.send_message("Only tournament admins can review submissions.", ephemeral=True)
        return False

    async def _state(self, interaction: discord.Interaction) -> ReviewState | None:
        sub = await self.bot.db.get_submission_by_message(interaction.message.id)  # type: ignore[union-attr]
        state = await load_review(self.bot, sub["id"]) if sub else None
        if state is None:
            await interaction.response.send_message("I can't find this submission in the database.", ephemeral=True)
            return None
        if state.sub["status"] != "pending":
            await interaction.response.send_message(
                f"This submission was already {state.sub['status']}.", ephemeral=True)
            return None
        return state

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success, emoji="✅",
                       custom_id="bgmi:review:approve")
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        state = await self._state(interaction)
        if state is None:
            return
        if not state.report.ok:
            await interaction.response.send_message(
                "**Can't approve yet:**\n" + "\n".join(f"• {e}" for e in state.report.errors), ephemeral=True)
            return

        t = state.tournament
        table = load_points_table(t["placement_points"])
        results = []
        for r in state.rows:
            placement_pts, kill_pts = points_for(r["rank"], r["kills"], table, t["kill_points"])
            results.append({"team_id": r["team_id"], "placement": r["rank"], "kills": r["kills"],
                            "placement_pts": placement_pts, "kill_pts": kill_pts})
        try:
            overwritten = await self.bot.db.approve_submission(state.sub["id"], interaction.user.id, results)
        except ValueError as exc:  # DatabaseError
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        fresh = await load_review(self.bot, state.sub["id"])
        assert fresh is not None
        await interaction.response.edit_message(embed=fresh.embed, view=None)
        if overwritten:
            await interaction.followup.send(
                f"Approved. {overwritten} existing result(s) for this match were overwritten.", ephemeral=True)
        await self.bot.post_leaderboard(t)

    @discord.ui.button(label="Edit", style=discord.ButtonStyle.secondary, emoji="✏️",
                       custom_id="bgmi:review:edit")
    async def edit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        state = await self._state(interaction)
        if state is not None:
            await interaction.response.send_modal(EditRowsModal(self.bot, state))

    @discord.ui.button(label="Reject", style=discord.ButtonStyle.danger, emoji="✖️",
                       custom_id="bgmi:review:reject")
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        state = await self._state(interaction)
        if state is not None:
            await interaction.response.send_modal(RejectModal(self.bot, state.sub["id"]))
