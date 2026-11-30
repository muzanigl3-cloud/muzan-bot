"""/leaderboard and /export."""
from __future__ import annotations

import asyncio
import io
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from services.excel_export import workbook_bytes
from utils.checks import UserError, admin_only, require_tournament
from utils.embeds import COLORS

if TYPE_CHECKING:  # pragma: no cover
    from bot import BGMIBot


class StandingsCog(commands.Cog):
    def __init__(self, bot: "BGMIBot"):
        self.bot = bot

    @app_commands.command(name="leaderboard", description="Overall standings, or the table for one match")
    @app_commands.describe(match="Show just this match (leave empty for overall standings)")
    async def leaderboard(self, interaction: discord.Interaction,
                          match: app_commands.Range[int, 1, 99] | None = None) -> None:
        t = await require_tournament(interaction)
        if match is None:
            await interaction.response.send_message(embed=await self.bot.build_leaderboard_embed(t))
            return
        results = await self.bot.db.list_results(t["id"], match)
        if not results:
            raise UserError(f"No verified results for match {match} yet.")
        lines = ["PL  TEAM                    KILLS  PTS"] + [
            f"{r['placement']:>2}  {r['team_name'][:22]:<22} {r['kills']:>5} {r['placement_pts'] + r['kill_pts']:>4}"
            for r in results]
        await interaction.response.send_message(embed=discord.Embed(
            title=f"{t['name']} — Match {match}", description="```\n" + "\n".join(lines) + "\n```",
            color=COLORS["info"]))

    @app_commands.command(name="export", description="Export the tournament to an Excel workbook")
    @admin_only()
    async def export(self, interaction: discord.Interaction) -> None:
        t = await require_tournament(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        teams = await self.bot.db.list_teams(t["id"])
        results = await self.bot.db.list_results(t["id"])
        subs = await self.bot.db.list_submissions(t["id"])
        data = await asyncio.to_thread(workbook_bytes, t, teams, results, subs)

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
        slug = re.sub(r"[^A-Za-z0-9]+", "_", t["name"]).strip("_")[:40] or "tournament"
        filename = f"{slug}_{stamp}.xlsx"
        await asyncio.to_thread((self.bot.settings.export_dir / filename).write_bytes, data)  # archive copy
        await interaction.followup.send(
            f"📊 Export for **{t['name']}** ({len(results)} result rows, {len(teams)} teams).",
            file=discord.File(io.BytesIO(data), filename=filename), ephemeral=True)


async def setup(bot: "BGMIBot") -> None:
    await bot.add_cog(StandingsCog(bot))
