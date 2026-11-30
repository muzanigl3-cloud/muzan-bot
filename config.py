"""Central configuration, loaded once from environment variables / .env."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:  # python-dotenv is optional; plain environment variables also work.
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

BASE_DIR = Path(__file__).resolve().parent

# Common BGMI scrim/tournament placement table (1 point per kill by default).
DEFAULT_PLACEMENT_POINTS: dict[int, int] = {
    1: 15, 2: 12, 3: 10, 4: 8, 5: 6, 6: 4, 7: 2, 8: 1,
}
DEFAULT_KILL_POINTS = 1


def _int_set(value: str) -> frozenset[int]:
    out: set[int] = set()
    for part in value.replace(";", ",").split(","):
        part = part.strip()
        if part:
            out.add(int(part))
    return frozenset(out)


@dataclass(frozen=True)
class Settings:
    discord_token: str
    gemini_api_key: str
    gemini_model: str = "gemini-3.5-flash"  # 2.5-flash is retired/retiring; override with GEMINI_MODEL
    guild_id: int | None = None  # set for instant slash-command sync while developing
    admin_role_name: str = "Tournament Admin"
    admin_user_ids: frozenset[int] = frozenset()
    db_path: Path = BASE_DIR / "data" / "bgmi.sqlite3"
    upload_dir: Path = BASE_DIR / "data" / "uploads"
    export_dir: Path = BASE_DIR / "data" / "exports"
    max_image_mb: int = 8
    max_image_side: int = 2048
    gemini_concurrency: int = 2
    match_threshold: float = 0.78   # fuzzy team-name match cut-off (0..1)
    low_confidence: float = 0.6     # rows below this are flagged for the admin
    dup_hash_distance: int = 4      # perceptual-hash Hamming distance treated as "same image"


def load_settings() -> Settings:
    token = os.getenv("DISCORD_TOKEN", "").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    missing = [n for n, v in (("DISCORD_TOKEN", token), ("GEMINI_API_KEY", gemini_key)) if not v]
    if missing:
        raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")

    guild = os.getenv("GUILD_ID", "").strip()
    data_dir = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
    return Settings(
        discord_token=token,
        gemini_api_key=gemini_key,
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash").strip(),
        guild_id=int(guild) if guild else None,
        admin_role_name=os.getenv("ADMIN_ROLE_NAME", "Tournament Admin").strip(),
        admin_user_ids=_int_set(os.getenv("ADMIN_USER_IDS", "")),
        db_path=data_dir / "bgmi.sqlite3",
        upload_dir=data_dir / "uploads",
        export_dir=data_dir / "exports",
        max_image_mb=int(os.getenv("MAX_IMAGE_MB", "8")),
        max_image_side=int(os.getenv("MAX_IMAGE_SIDE", "2048")),
        gemini_concurrency=int(os.getenv("GEMINI_CONCURRENCY", "2")),
        match_threshold=float(os.getenv("MATCH_THRESHOLD", "0.78")),
        low_confidence=float(os.getenv("LOW_CONFIDENCE", "0.6")),
        dup_hash_distance=int(os.getenv("DUP_HASH_DISTANCE", "4")),
    )
