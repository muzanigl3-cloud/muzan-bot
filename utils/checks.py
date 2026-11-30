"""Permission checks and shared helpers for commands."""
from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

import discord
from discord import app_commands

if TYPE_CHECKING:  # pragma: no cover
    from bot import BGMIBot


class UserError(Exception):
    """A problem the user can fix; the message is shown to them verbatim (ephemeral)."""


def is_admin(interaction: discord.Interaction) -> bool:
    bot: "BGMIBot" = interaction.client  # type: ignore[assignment]
    user = interaction.user
    if user.id in bot.settings.admin_user_ids:
        return True
    if isinstance(user, discord.Member):
        perms = user.guild_permissions
        if perms.administrator or perms.manage_guild:
            return True
        wanted = bot.settings.admin_role_name.casefold()
        return any(role.name.casefold() == wanted for role in user.roles)
    return False


def admin_only():
    """app_commands check: server admins, the configured admin role, or ADMIN_USER_IDS."""
    async def predicate(interaction: discord.Interaction) -> bool:
        if is_admin(interaction):
            return True
        raise app_commands.CheckFailure(
            "You need the **Manage Server** permission or the tournament admin role to do that.")

    return app_commands.check(predicate)


async def require_tournament(interaction: discord.Interaction, *, must_be_open: bool = False) -> sqlite3.Row:
    bot: "BGMIBot" = interaction.client  # type: ignore[assignment]
    if interaction.guild_id is None:
        raise UserError("This command only works inside a server.")
    t = await bot.db.get_active_tournament(interaction.guild_id)
    if t is None:
        raise UserError("There's no active tournament. An admin can start one with `/tournament create`.")
    if must_be_open and t["status"] != "open":
        raise UserError(f"**{t['name']}** is closed for new submissions.")
    return t
