"""/tournament ... : create and configure the active tournament."""
from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from config import DEFAULT_PLACEMENT_POINTS
from services.scoring import format_points_table, load_points_table, parse_points_table
from utils.checks import UserError, admin_only, require_tournament
from utils.embeds import COLORS

if TYPE_CHECKING:  # pragma: no cover
    from bot import BGMIBot

NEEDED_PERMS = ("view_channel", "send_messages", "embed_links", "attach_files")


def _check_channel_perms(channel: discord.TextChannel, me: discord.Member) -> None:
    perms = channel.permissions_for(me)
    missing = [p.replace("_", " ") for p in NEEDED_PERMS if not getattr(perms, p)]
    if missing:
        raise UserError(f"I'm missing permissions in {channel.mention}: {', '.join(missing)}.")


class TournamentCog(commands.GroupCog, name="tournament", description="Create and manage the tournament"):
    def __init__(self, bot: "BGMIBot"):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="create", description="Start a new tournament (becomes the active one)")
    @app_commands.describe(
        name="Tournament name",
        review_channel="Private admin channel where submissions are verified",
        results_channel="Public channel for the live standings (optional)",
        max_teams="Number of team slots (default 25)",
        kill_points="Points per kill (default 1)",
        placement_points="e.g. '1=15,2=12,3=10' or '15,12,10,8,6,4,2,1' (default BGMI table)",
    )
    @admin_only()
    async def create(
        self, interaction: discord.Interaction,
        name: app_commands.Range[str, 3, 60],
        review_channel: discord.TextChannel,
        results_channel: discord.TextChannel | None = None,
        max_teams: app_commands.Range[int, 2, 100] = 25,
        kill_points: app_commands.Range[int, 0, 10] = 1,
        placement_points: str | None = None,
    ) -> None:
        if interaction.guild is None:
            raise UserError("Run this inside a server.")
        try:
            table = parse_points_table(placement_points) if placement_points else dict(DEFAULT_PLACEMENT_POINTS)
        except ValueError as exc:
            raise UserError(str(exc)) from exc
        me = interaction.guild.me
        _check_channel_perms(review_channel, me)
        if results_channel:
            _check_channel_perms(results_channel, me)

        await self.bot.db.create_tournament(
            guild_id=interaction.guild.id, name=name, max_teams=max_teams, kill_points=kill_points,
            placement_points=table, review_channel_id=review_channel.id,
            results_channel_id=results_channel.id if results_channel else None,
            created_by=interaction.user.id)
        await interaction.response.send_message(
            f"🏁 **{name}** created and set as the active tournament.\n"
            f"Next: add teams with `/slots add` or `/slots import`, then players can use `/result submit`.",
            ephemeral=True)

    @app_commands.command(name="info", description="Show the active tournament's settings")
    async def info(self, interaction: discord.Interaction) -> None:
        t = await require_tournament(interaction)
        teams = await self.bot.db.list_teams(t["id"])
        status = await self.bot.db.match_status(t["id"])
        embed = discord.Embed(title=t["name"], color=COLORS["info"])
        embed.add_field(name="Status", value=t["status"].title())
        embed.add_field(name="Teams", value=f"{len(teams)} / {t['max_teams']}")
        embed.add_field(name="Matches with data", value=str(len(status)))
        embed.add_field(name="Kill points", value=str(t["kill_points"]))
        embed.add_field(name="Placement points",
                        value=format_points_table(load_points_table(t["placement_points"])), inline=False)
        embed.add_field(name="Review channel", value=f"<#{t['review_channel_id']}>")
        if t["results_channel_id"]:
            embed.add_field(name="Results channel", value=f"<#{t['results_channel_id']}>")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="points", description="Change the points system (affects future approvals only)")
    @app_commands.describe(placement_points="e.g. '1=15,2=12,3=10' or '15,12,10,8,6,4,2,1'",
                           kill_points="Points per kill")
    @admin_only()
    async def points(
        self, interaction: discord.Interaction, placement_points: str,
        kill_points: app_commands.Range[int, 0, 10] | None = None,
    ) -> None:
        t = await require_tournament(interaction)
        try:
            table = parse_points_table(placement_points)
        except ValueError as exc:
            raise UserError(str(exc)) from exc
        fields: dict = {"placement_points": table}
        if kill_points is not None:
            fields["kill_points"] = kill_points
        await self.bot.db.update_tournament(t["id"], **fields)
        await interaction.response.send_message(
            f"Points updated: {format_points_table(table)}"
            + (f", {kill_points} per kill" if kill_points is not None else "")
            + ".\nAlready-approved matches keep the points they were approved with.", ephemeral=True)

    @app_commands.command(name="close", description="Stop accepting new result submissions")
    @admin_only()
    async def close(self, interaction: discord.Interaction) -> None:
        t = await require_tournament(interaction)
        await self.bot.db.update_tournament(t["id"], status="closed")
        await interaction.response.send_message(
            f"**{t['name']}** is closed for new submissions. Pending ones can still be reviewed.", ephemeral=True)

    @app_commands.command(name="reopen", description="Accept result submissions again")
    @admin_only()
    async def reopen(self, interaction: discord.Interaction) -> None:
        t = await require_tournament(interaction)
        await self.bot.db.update_tournament(t["id"], status="open")
        await interaction.response.send_message(f"**{t['name']}** is open for submissions.", ephemeral=True)


async def setup(bot: "BGMIBot") -> None:
    await bot.add_cog(TournamentCog(bot))
