"""Gemini Vision wrapper: screenshots in, validated structured data out.

The model is asked for JSON (response_mime_type=application/json) and every reply is
re-validated with pydantic, so a malformed or hallucinated reply never reaches the database.
`google-genai` is imported lazily so the rest of the bot (and the test-suite) works without it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from services.images import PreparedImage

log = logging.getLogger(__name__)

RETRYABLE_CODES = {408, 429, 500, 502, 503, 504}


class VisionError(RuntimeError):
    """Gemini failed or returned something unusable; the message is safe to show to users."""


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    digits = re.sub(r"[^\d]", "", str(value))
    return int(digits) if digits else None


class ResultRow(BaseModel):
    rank: int | None = None
    team_name: str = ""
    kills: int | None = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)

    @field_validator("rank", "kills", mode="before")
    @classmethod
    def _int(cls, v: Any) -> int | None:
        return _to_int(v)

    @field_validator("team_name", mode="before")
    @classmethod
    def _name(cls, v: Any) -> str:
        return "" if v is None else str(v).strip()

    @field_validator("confidence", mode="before")
    @classmethod
    def _conf(cls, v: Any) -> float:
        try:
            return min(1.0, max(0.0, float(v)))
        except (TypeError, ValueError):
            return 0.5


class ResultSheet(BaseModel):
    is_result_screen: bool = True
    rows: list[ResultRow] = Field(default_factory=list)
    notes: str = ""


class SlotRow(BaseModel):
    slot_no: int | None = None
    team_name: str = ""
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)

    @field_validator("slot_no", mode="before")
    @classmethod
    def _int(cls, v: Any) -> int | None:
        return _to_int(v)

    @field_validator("team_name", mode="before")
    @classmethod
    def _name(cls, v: Any) -> str:
        return "" if v is None else str(v).strip()

    @field_validator("confidence", mode="before")
    @classmethod
    def _conf(cls, v: Any) -> float:
        try:
            return min(1.0, max(0.0, float(v)))
        except (TypeError, ValueError):
            return 0.5


class SlotSheet(BaseModel):
    is_slot_list: bool = True
    rows: list[SlotRow] = Field(default_factory=list)
    notes: str = ""


RESULT_PROMPT = """You are reading a screenshot from the mobile game BGMI (Battlegrounds Mobile India).
It should be a match-result / team-ranking screen from a custom-room tournament match.

Extract EVERY team row that is visible. For each row return:
- rank: the placement number as an integer (1 = winner / "Chicken Dinner").
- team_name: the team or squad name exactly as displayed (keep capitalisation, symbols and clan tags).
  If only individual player names are shown, use the team name if one is shown, otherwise the first player's name.
- kills: the team's TOTAL eliminations/finishes as an integer. If only per-player kills are shown, add them up and say so in notes.
- confidence: 0.0-1.0, how sure you are that the row was read correctly.

Rules:
- Read only what is visible. Never invent, guess or "complete" rows. Use null for unreadable values.
- Do not calculate points. Ignore ads, chat, buttons and other UI.
- If this is NOT a BGMI result or ranking screen, set is_result_screen to false and rows to [].

Reply with ONLY this JSON object:
{"is_result_screen": true, "rows": [{"rank": 1, "team_name": "string", "kills": 0, "confidence": 0.9}], "notes": "string"}"""

SLOT_PROMPT = """You are reading a screenshot of an esports tournament SLOT LIST (a table of team slots and team names),
for a BGMI (Battlegrounds Mobile India) event.

Extract EVERY team that is visible. For each row return:
- slot_no: the slot number as an integer, or null if the list has no numbers.
- team_name: the team name exactly as displayed (keep capitalisation and symbols).
- confidence: 0.0-1.0, how sure you are the row was read correctly.

Rules:
- Read only what is visible. Never invent teams. Keep the on-screen order.
- If this is not a slot/team list, set is_slot_list to false and rows to [].

Reply with ONLY this JSON object:
{"is_slot_list": true, "rows": [{"slot_no": 1, "team_name": "string", "confidence": 0.9}], "notes": "string"}"""


def extract_json(text: str) -> Any:
    """Parse the model's reply, tolerating ```json fences or stray prose around the object."""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start:end + 1])
        raise


class GeminiVision:
    def __init__(self, api_key: str, model: str = "gemini-3.5-flash", concurrency: int = 2,
                 client: Any = None):
        """`client` lets tests inject a fake exposing `aio.models.generate_content`."""
        self._types: Any = None
        if client is None:
            try:
                from google import genai
                from google.genai import types
            except ImportError as exc:  # pragma: no cover
                raise RuntimeError("Install google-genai:  pip install google-genai") from exc
            client = genai.Client(api_key=api_key)
            self._types = types
        self._client = client
        self.model = model
        self._sem = asyncio.Semaphore(max(1, concurrency))

    # ----------------------------------------------------------------- public API
    async def parse_result_screen(self, image: PreparedImage) -> ResultSheet:
        sheet = await self._parse(RESULT_PROMPT, image, ResultSheet)
        if not sheet.is_result_screen or not sheet.rows:
            raise VisionError("That doesn't look like a BGMI result/ranking screen, or no team rows were readable.")
        return sheet

    async def parse_slot_list(self, image: PreparedImage) -> SlotSheet:
        sheet = await self._parse(SLOT_PROMPT, image, SlotSheet)
        if not sheet.is_slot_list or not sheet.rows:
            raise VisionError("That doesn't look like a slot list, or no teams were readable.")
        return sheet

    # ------------------------------------------------------------------- internals
    async def _parse(self, prompt: str, image: PreparedImage, model_cls: type[BaseModel]):
        last_err: Exception | None = None
        for attempt in range(2):  # second attempt = one "repair" retry on bad JSON
            text = await self._generate(prompt, image)
            try:
                return model_cls.model_validate(extract_json(text))
            except (json.JSONDecodeError, ValidationError) as exc:
                last_err = exc
                log.warning("Gemini returned unparsable output (attempt %d): %s", attempt + 1, exc)
        raise VisionError("The vision model returned an unreadable answer. Please try again.") from last_err

    async def _generate(self, prompt: str, image: PreparedImage) -> str:
        if self._types is not None:
            contents: list[Any] = [
                self._types.Part.from_bytes(data=image.data, mime_type=image.mime), prompt]
            config: Any = self._types.GenerateContentConfig(
                response_mime_type="application/json", temperature=0.0)
        else:  # injected fake client (tests)
            contents = [image, prompt]
            config = {"response_mime_type": "application/json", "temperature": 0.0}

        delay = 1.0
        for attempt in range(4):
            try:
                async with self._sem:
                    resp = await self._client.aio.models.generate_content(
                        model=self.model, contents=contents, config=config)
                text = getattr(resp, "text", None)
                if not text:
                    raise VisionError("The vision model returned an empty answer (possibly blocked).")
                return text
            except VisionError:
                raise
            except Exception as exc:  # SDK raises google.genai.errors.APIError subclasses
                code = getattr(exc, "code", None)
                if code in RETRYABLE_CODES and attempt < 3:
                    log.warning("Gemini %s, retrying in %.0fs", code, delay)
                    await asyncio.sleep(delay)
                    delay *= 2
                    continue
                log.exception("Gemini request failed")
                if code == 404:
                    log.error("Gemini model '%s' was not found (retired?). Set GEMINI_MODEL to a current model.",
                              self.model)
                    raise VisionError("The configured vision model isn't available any more. "
                                      "An admin needs to update `GEMINI_MODEL`.") from exc
                if code == 429:
                    raise VisionError("The vision service is rate-limited right now. Try again shortly.") from exc
                raise VisionError("The vision service failed. Please try again in a moment.") from exc
        raise VisionError("The vision service is unavailable.")  # pragma: no cover
