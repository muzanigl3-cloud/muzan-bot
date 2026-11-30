"""/result ... : submit screenshots, track status, and correct recorded results."""
from __future__ import annotations

import asyncio
import io
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from services.images import prepare_attachment
from services.matching import match_rows
from ui.review_view import ReviewView, load_review
from utils.checks import UserError, admin_only, require_tournament
from utils.embeds import COLORS, submission_filename

if TYPE_CHECKING:  # pragma: no cover
    from bot import BGMIBot


class ResultsCog(commands.GroupCog, name="result", description="Submit and verify match results"):
    def __init__(self, bot: "BGMIBot"):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="submit", description="Submit a match result screenshot for admin verification")
    @app_commands.describe(match="Match number (1, 2, 3...)", screenshot="Screenshot of the result / ranking screen")
    async def submit(self, interaction: discord.Interaction, match: app_commands.Range[int, 1, 99],
                     screenshot: discord.Attachment) -> None:
        bot, settings = self.bot, self.bot.settings
        t = await require_tournament(interaction, must_be_open=True)
        if not t["review_channel_id"]:
            raise UserError("This tournament has no review channel configured.")
        await interaction.response.defer(ephemeral=True, thinking=True)

        teams = await bot.db.list_teams(t["id"])
        if not teams:
            raise UserError("The slot list is empty. An admin must add teams first.")

        img = await prepare_attachment(screenshot, max_mb=settings.max_image_mb, max_side=settings.max_image_side)

        def duplicate_msg(dup) -> str:
            return (f"That screenshot was already submitted (submission #{dup['id']}, {dup['status']}, "
                    f"match {dup['match_no']}).")

        # Cheap early check so we don't pay for a Gemini call on a duplicate.
        dup = await bot.db.find_duplicate(t["id"], img.sha256, img.dhash, settings.dup_hash_distance)
        if dup:
            raise UserError(duplicate_msg(dup))

        sheet = await bot.vision.parse_result_screen(img)
        rows = match_rows([r.model_dump() for r in sheet.rows], teams, settings.match_threshold)

        channel = bot.get_channel(t["review_channel_id"]) or await bot.fetch_channel(t["review_channel_id"])
        async with bot.submit_lock:  # re-check + insert atomically vs. concurrent uploads
            dup = await bot.db.find_duplicate(t["id"], img.sha256, img.dhash, settings.dup_hash_distance)
            if dup:
                raise UserError(duplicate_msg(dup))
            sub_id = await bot.db.create_submission(
                tournament_id=t["id"], match_no=match, submitted_by=interaction.user.id,
                image_sha256=img.sha256, image_dhash=img.dhash, rows=rows, notes=sheet.notes)

        path = settings.upload_dir / f"t{t['id']}" / submission_filename(sub_id)

        def save() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(img.data)

        await asyncio.to_thread(save)
        await bot.db.set_submission_image(sub_id, str(path))

        state = await load_review(bot, sub_id)
        assert state is not None
        try:
            message = await channel.send(  # type: ignore[union-attr]
                embed=state.embed, view=ReviewView(bot),
                file=discord.File(io.BytesIO(img.data), filename=submission_filename(sub_id)))
        except discord.HTTPException as exc:
            await bot.db.delete_submission(sub_id)
            raise UserError("I couldn't post to the review channel. Please tell an admin.") from exc
        await bot.db.set_review_message(sub_id, channel.id, message.id)

        matched = sum(1 for r in rows if r["team_id"] is not None)
        await interaction.followup.send(
            f"✅ Submission **#{sub_id}** for match **{match}** is waiting for admin review "
            f"({matched}/{len(rows)} teams recognised).", ephemeral=True)

    @app_commands.command(name="status", description="Which matches have verified results")
    async def status(self, interaction: discord.Interaction) -> None:
        t = await require_tournament(interaction)
        rows = await self.bot.db.match_status(t["id"])
        if not rows:
            body = "_No submissions yet._"
        else:
            lines = ["MATCH  TEAMS  PENDING  REJECTED"] + [
                f"{r['match_no']:>5}  {r['teams_recorded']:>5}  {r['pending']:>7}  {r['rejected']:>8}" for r in rows]
            body = "```\n" + "\n".join(lines) + "\n```"
        await interaction.response.send_message(
            embed=discord.Embed(title=f"{t['name']} — Match status", description=body, color=COLORS["info"]),
            ephemeral=True)

    @app_commands.command(name="pending", description="List submissions waiting for review")
    @admin_only()
    async def pending(self, interaction: discord.Interaction) -> None:
        t = await require_tournament(interaction)
        subs = await self.bot.db.list_submissions(t["id"], "pending")
        if not subs:
            await interaction.response.send_message("Nothing is waiting for review. 🎉", ephemeral=True)
            return
        lines = []
        for s in subs[:20]:
            link = (f"https://discord.com/channels/{interaction.guild_id}/{s['review_channel_id']}/"
                    f"{s['review_message_id']}") if s["review_message_id"] else "(no message)"
            lines.append(f"• #{s['id']} · match {s['match_no']} · <@{s['submitted_by']}> · [review]({link})")
        more = f"\n…and {len(subs) - 20} more." if len(subs) > 20 else ""
        await interaction.response.send_message("\n".join(lines) + more, ephemeral=True)

    @app_commands.command(name="remove", description="Delete one team's recorded result for a match")
    @app_commands.describe(match="Match number", slot="Team's slot number")
    @admin_only()
    async def remove(self, interaction: discord.Interaction, match: app_commands.Range[int, 1, 99],
                     slot: app_commands.Range[int, 1, 100]) -> None:
        t = await require_tournament(interaction)
        if not await self.bot.db.delete_result(t["id"], match, slot):
            raise UserError(f"No recorded result for slot {slot} in match {match}.")
        await interaction.response.send_message(f"Removed slot {slot}'s result from match {match}.", ephemeral=True)
        await self.bot.post_leaderboard(t)


async def setup(bot: "BGMIBot") -> None:
    await bot.add_cog(ResultsCog(bot))
