"""Confirmation step for slot lists parsed from a screenshot."""
from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from utils.embeds import COLORS

if TYPE_CHECKING:  # pragma: no cover
    from bot import BGMIBot


class SlotImportView(discord.ui.View):
    def __init__(self, bot: "BGMIBot", owner_id: int, tournament_id: int,
                 entries: list[tuple[int, str]], max_teams: int):
        super().__init__(timeout=600)
        self.bot, self.owner_id = bot, owner_id
        self.tournament_id, self.entries, self.max_teams = tournament_id, entries, max_teams

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await interaction.response.send_message("Only the admin who ran the import can confirm it.", ephemeral=True)
        return False

    async def on_timeout(self) -> None:
        self.entries = []

    @discord.ui.button(label="Save slots", style=discord.ButtonStyle.success, emoji="💾")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        applied, skipped = await self.bot.db.upsert_slots(self.tournament_id, self.entries)
        lines = [f"Saved **{len(applied)}** slot(s)."]
        if skipped:
            lines.append("Skipped:\n" + "\n".join(f"• slot {s} '{n}': {why}" for s, n, why in skipped))
        self.stop()
        await interaction.response.edit_message(
            embed=discord.Embed(description="\n".join(lines), color=COLORS["approved"]), view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(
            embed=discord.Embed(description="Import cancelled. Nothing was saved.", color=COLORS["rejected"]),
            view=None)
