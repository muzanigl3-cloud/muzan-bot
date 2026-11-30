"""The Bot subclass: wiring, error handling and shared leaderboard helpers."""
from __future__ import annotations

import asyncio
import logging
import sqlite3

import discord
from discord import app_commands
from discord.ext import commands

from config import Settings
from database import Database, DatabaseError
from services.gemini_vision import GeminiVision, VisionError
from services.images import ImageError
from services.scoring import build_leaderboard
from ui.review_view import ReviewView
from utils.checks import UserError
from utils.embeds import leaderboard_embed

log = logging.getLogger(__name__)

EXTENSIONS = (
    "cogs.tournament",
    "cogs.slots",
    "cogs.results",
    "cogs.standings",
)

# Errors whose message is safe and useful to show to the person who triggered them.
FRIENDLY_ERRORS = (UserError, ImageError, VisionError, DatabaseError)


class BGMIBot(commands.Bot):
    def __init__(self, settings: Settings):
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default(),
                         help_command=None)
        self.settings = settings
        self.db = Database(settings.db_path)
        self.vision = GeminiVision(settings.gemini_api_key, settings.gemini_model,
                                   settings.gemini_concurrency)
        self.submit_lock = asyncio.Lock()  # serialises "duplicate check + insert" for submissions

    async def setup_hook(self) -> None:
        self.db.connect()
        self.settings.upload_dir.mkdir(parents=True, exist_ok=True)
        self.settings.export_dir.mkdir(parents=True, exist_ok=True)
        self.add_view(ReviewView(self))  # keeps Approve/Edit/Reject alive across restarts
        for ext in EXTENSIONS:
            await self.load_extension(ext)
        self.tree.on_error = self.on_tree_error

        if self.settings.guild_id:  # guild sync is instant; global sync can take up to an hour
            guild = discord.Object(id=self.settings.guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()

    async def on_ready(self) -> None:
        log.info("Logged in as %s (%s) in %d guild(s)", self.user, getattr(self.user, "id", "?"), len(self.guilds))

    async def close(self) -> None:
        self.db.close()
        await super().close()

    # --------------------------------------------------------------- error handling
    async def on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        original = getattr(error, "original", error)
        if isinstance(error, app_commands.CheckFailure):
            message = str(error) or "You can't use this command."
        elif isinstance(original, FRIENDLY_ERRORS):
            message = str(original)
        else:
            log.error("Unhandled error in /%s", getattr(interaction.command, "qualified_name", "?"),
                      exc_info=original)
            message = "Something went wrong on my side. Please try again; if it keeps happening, tell an admin."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            log.warning("Could not deliver error message to user", exc_info=True)

    # ----------------------------------------------------------- leaderboard helpers
    async def build_leaderboard_embed(self, tournament: sqlite3.Row) -> discord.Embed:
        teams = await self.db.list_teams(tournament["id"])
        results = await self.db.list_results(tournament["id"])
        board = build_leaderboard(teams, results)
        return leaderboard_embed(tournament, board, matches_played=len({r["match_no"] for r in results}))

    async def post_leaderboard(self, tournament: sqlite3.Row) -> None:
        """Keep ONE live standings message in the results channel, editing it on every approval."""
        channel_id = tournament["results_channel_id"]
        if not channel_id:
            return
        fresh = await self.db.get_tournament(tournament["id"])  # message id may have changed
        embed = await self.build_leaderboard_embed(fresh)
        try:
            channel = self.get_channel(channel_id) or await self.fetch_channel(channel_id)
            message_id = fresh["leaderboard_message_id"]
            if message_id:
                try:
                    await channel.get_partial_message(message_id).edit(embed=embed)  # type: ignore[union-attr]
                    return
                except discord.NotFound:
                    pass
            msg = await channel.send(embed=embed)  # type: ignore[union-attr]
            await self.db.update_tournament(fresh["id"], leaderboard_message_id=msg.id)
        except discord.HTTPException:
            log.warning("Could not update the leaderboard message", exc_info=True)
