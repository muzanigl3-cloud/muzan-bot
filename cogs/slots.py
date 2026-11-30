"""/slots ... : the registered team list (manual entry or imported from a screenshot)."""
from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from services.images import prepare_attachment
from ui.slot_import_view import SlotImportView
from utils.checks import UserError, admin_only, require_tournament
from utils.embeds import COLORS, slot_list_text

if TYPE_CHECKING:  # pragma: no cover
    from bot import BGMIBot


class SlotsCog(commands.GroupCog, name="slots", description="Manage the tournament slot list"):
    def __init__(self, bot: "BGMIBot"):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="show", description="Show the slot list")
    async def show(self, interaction: discord.Interaction) -> None:
        t = await require_tournament(interaction)
        teams = await self.bot.db.list_teams(t["id"])
        embed = discord.Embed(title=f"{t['name']} — Slot list", description=slot_list_text(teams),
                              color=COLORS["info"])
        embed.set_footer(text=f"{len(teams)} / {t['max_teams']} slots filled")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="add", description="Add or rename a team in a slot")
    @app_commands.describe(slot="Slot number", team_name="Team name")
    @admin_only()
    async def add(self, interaction: discord.Interaction, slot: app_commands.Range[int, 1, 100],
                  team_name: app_commands.Range[str, 2, 40]) -> None:
        t = await require_tournament(interaction)
        if slot > t["max_teams"]:
            raise UserError(f"This tournament only has {t['max_teams']} slots.")
        applied, skipped = await self.bot.db.upsert_slots(t["id"], [(slot, team_name.strip())])
        if skipped:
            raise UserError(f"'{team_name}' is already used by another slot.")
        await interaction.response.send_message(f"Slot **{slot}** → **{team_name.strip()}**", ephemeral=True)

    @app_commands.command(name="remove", description="Remove the team in a slot")
    @admin_only()
    async def remove(self, interaction: discord.Interaction, slot: app_commands.Range[int, 1, 100]) -> None:
        t = await require_tournament(interaction)
        if not await self.bot.db.remove_team(t["id"], slot):
            raise UserError(f"Slot {slot} is empty.")
        await interaction.response.send_message(f"Removed slot **{slot}**.", ephemeral=True)

    @app_commands.command(name="clear", description="Delete the whole slot list (only before any results exist)")
    @app_commands.describe(confirm="Set to True to confirm")
    @admin_only()
    async def clear(self, interaction: discord.Interaction, confirm: bool) -> None:
        t = await require_tournament(interaction)
        if not confirm:
            raise UserError("Nothing deleted. Run again with `confirm: True` to clear the slot list.")
        n = await self.bot.db.clear_teams(t["id"])
        await interaction.response.send_message(f"Cleared {n} slot(s).", ephemeral=True)

    @app_commands.command(name="import", description="Read the slot list from a screenshot (Gemini Vision)")
    @app_commands.describe(screenshot="Screenshot of the slot list / team list")
    @admin_only()
    async def import_(self, interaction: discord.Interaction, screenshot: discord.Attachment) -> None:
        t = await require_tournament(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        settings = self.bot.settings
        img = await prepare_attachment(screenshot, max_mb=settings.max_image_mb, max_side=settings.max_image_side)
        sheet = await self.bot.vision.parse_slot_list(img)

        current = {team["slot_no"]: team["team_name"] for team in await self.bot.db.list_teams(t["id"])}
        entries: list[tuple[int, str]] = []
        notes: list[str] = []
        seen_slots: set[int] = set()
        seen_names: set[str] = set()
        for position, row in enumerate(sheet.rows, start=1):
            name = row.team_name.strip()
            slot = row.slot_no or position  # no number on screen -> use on-screen order
            if not name:
                continue
            if not 1 <= slot <= t["max_teams"]:
                notes.append(f"Skipped '{name}': slot {slot} is outside 1-{t['max_teams']}.")
            elif slot in seen_slots or name.casefold() in seen_names:
                notes.append(f"Skipped '{name}': duplicate slot or name in the screenshot.")
            elif len(name) > 40:
                notes.append(f"Skipped '{name[:20]}…': name is too long.")
            else:
                seen_slots.add(slot)
                seen_names.add(name.casefold())
                entries.append((slot, name))
                if row.confidence < settings.low_confidence:
                    notes.append(f"Slot {slot} '{name}' was read with low confidence.")
        if not entries:
            raise UserError("I couldn't extract any usable teams from that image.")

        renames = [f"slot {s}: '{current[s]}' → '{n}'" for s, n in entries
                   if s in current and current[s].casefold() != n.casefold()]
        preview = "```\n" + "\n".join(f"{s:>3}  {n}" for s, n in sorted(entries)) + "\n```"
        embed = discord.Embed(title="Slot list preview — nothing is saved yet",
                              description=preview[:4000], color=COLORS["pending"])
        if renames:
            embed.add_field(name="Will rename", value="\n".join(renames[:8])[:1000], inline=False)
        if notes:
            embed.add_field(name="⚠️ Notes", value="\n".join(f"• {n}" for n in notes[:8])[:1000], inline=False)
        embed.set_footer(text="Compare with your screenshot, then press Save slots.")
        view = SlotImportView(self.bot, interaction.user.id, t["id"], sorted(entries), t["max_teams"])
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)


async def setup(bot: "BGMIBot") -> None:
    await bot.add_cog(SlotsCog(bot))
