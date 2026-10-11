"""The fixed universe rule over a Jupiter token record. Starting values are a-priori; reasons are stable codes."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from prediction_engine.config import MemecoinSettings


class UniverseReason(StrEnum):
    EXCLUDED_MINT = "excluded_mint"
    EXCLUDED_TAG = "excluded_tag"
    NO_FIRST_POOL = "no_first_pool"
    TOO_YOUNG = "too_young"
    NO_LIQUIDITY_DATA = "no_liquidity_data"
    LOW_LIQUIDITY = "low_liquidity"
    NO_VOLUME_DATA = "no_volume_data"
    LOW_VOLUME = "low_volume"
    MINT_AUTHORITY_ACTIVE = "mint_authority_not_disabled"
    FREEZE_AUTHORITY_ACTIVE = "freeze_authority_not_disabled"
    HOLDERS_UNKNOWN = "holders_unknown"
    FEW_HOLDERS = "few_holders"


@dataclass(frozen=True)
class Evaluation:
    mint: str
    symbol: str
    passed: bool
    reasons: tuple[str, ...]
    age_days: float | None
    liquidity_usd: float | None
    volume_24h_usd: float | None
    holder_count: int | None
    mint_disabled: bool | None
    freeze_disabled: bool | None
    tags: tuple[str, ...]


def _number(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def evaluate_token(token: dict, now: datetime, settings: MemecoinSettings) -> Evaluation:
    mint = str(token.get("id") or "")
    audit = token.get("audit") if isinstance(token.get("audit"), dict) else {}
    first_pool = token.get("firstPool") if isinstance(token.get("firstPool"), dict) else {}
    stats = token.get("stats24h") if isinstance(token.get("stats24h"), dict) else {}
    created = _time(first_pool.get("createdAt"))
    age_days = (now - created).total_seconds() / 86400 if created else None
    liquidity = _number(token.get("liquidity"))
    buy, sell = _number(stats.get("buyVolume")), _number(stats.get("sellVolume"))
    volume = buy + sell if buy is not None and sell is not None else None
    holders_raw = token.get("holderCount")
    holders = holders_raw if isinstance(holders_raw, int) and not isinstance(holders_raw, bool) else None
    mint_disabled, freeze_disabled = _flag(audit.get("mintAuthorityDisabled")), _flag(audit.get("freezeAuthorityDisabled"))
    tags_raw = token.get("tags")
    tags = tuple(tag for tag in tags_raw if isinstance(tag, str)) if isinstance(tags_raw, list) else ()

    reasons: list[UniverseReason] = []
    if mint in settings.universe_excluded_mints:
        reasons.append(UniverseReason.EXCLUDED_MINT)
    if set(tags) & set(settings.universe_excluded_tags):
        reasons.append(UniverseReason.EXCLUDED_TAG)
    if age_days is None:
        reasons.append(UniverseReason.NO_FIRST_POOL)
    elif age_days < settings.universe_min_age_days:
        reasons.append(UniverseReason.TOO_YOUNG)
    if liquidity is None:
        reasons.append(UniverseReason.NO_LIQUIDITY_DATA)
    elif liquidity < settings.universe_min_liquidity_usd:
        reasons.append(UniverseReason.LOW_LIQUIDITY)
    if volume is None:
        reasons.append(UniverseReason.NO_VOLUME_DATA)
    elif volume < settings.universe_min_volume_24h_usd:
        reasons.append(UniverseReason.LOW_VOLUME)
    if mint_disabled is not True:
        reasons.append(UniverseReason.MINT_AUTHORITY_ACTIVE)
    if freeze_disabled is not True:
        reasons.append(UniverseReason.FREEZE_AUTHORITY_ACTIVE)
    if settings.universe_min_holders is not None:
        if holders is None:
            reasons.append(UniverseReason.HOLDERS_UNKNOWN)
        elif holders < settings.universe_min_holders:
            reasons.append(UniverseReason.FEW_HOLDERS)
    return Evaluation(
        mint=mint, symbol=str(token.get("symbol") or ""), passed=not reasons, reasons=tuple(r.value for r in reasons),
        age_days=age_days, liquidity_usd=liquidity, volume_24h_usd=volume, holder_count=holders,
        mint_disabled=mint_disabled, freeze_disabled=freeze_disabled, tags=tags,
    )


def rule_description(settings: MemecoinSettings) -> dict:
    """What is stored next to every photo so the rule in force at that time is auditable."""
    return {
        "min_age_days": settings.universe_min_age_days, "min_liquidity_usd": settings.universe_min_liquidity_usd,
        "min_volume_24h_usd": settings.universe_min_volume_24h_usd, "min_holders": settings.universe_min_holders,
        "excluded_tags": sorted(settings.universe_excluded_tags), "excluded_mints": sorted(settings.universe_excluded_mints),
    }
