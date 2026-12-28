from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger("mini-muse.quota_pricing")

try:
    BEIJING_TZ = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:
    BEIJING_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")

# Configurable pricing & quota constants
USD_TO_CNY_RATE: float = 7.2
DEFAULT_USER_QUOTA_CNY: float = 3.0
SHARED_WEB_SEARCH_COST_CNY: float = 0.01
TOKENS_PER_MILLION: float = 1_000_000.0
OFF_PEAK_MULTIPLIER: float = 0.5
# DeepSeek prompt cache hit is billed at 10% of cache-miss input price.
CACHE_HIT_INPUT_MULTIPLIER: float = 0.1

# Beijing Time workday peak windows: [09:00, 12:00) and [14:00, 18:00)
PEAK_HOUR_WINDOWS: tuple[tuple[int, int], ...] = ((9, 12), (14, 18))


@dataclass(frozen=True)
class ModelPricing:
    tier: str
    label: str
    input_peak_usd_per_m: float
    output_peak_usd_per_m: float


PRICING_TABLE: dict[str, ModelPricing] = {
    "flash": ModelPricing(
        tier="flash",
        label="DeepSeek V4.1 Flash",
        input_peak_usd_per_m=0.30,
        output_peak_usd_per_m=1.20,
    ),
    "pro": ModelPricing(
        tier="pro",
        label="DeepSeek V4 Pro",
        input_peak_usd_per_m=1.32,
        output_peak_usd_per_m=3.96,
    ),
}

_PRO_MODEL_RE = re.compile(
    r"(?:^|[/:\s_-])(?:deepseek[-_.\s/]*)?v4(?:\.\d+)?[-_.\s/]*pro(?:$|[/:\s_-])"
    r"|(?:^|[/:\s_-])deepseek[-_.\s/]*pro(?:$|[/:\s_-])",
    re.IGNORECASE,
)
_FLASH_MODEL_RE = re.compile(
    r"(?:^|[/:\s_-])(?:deepseek[-_.\s/]*)?(?:v4(?:\.\d+)?[-_.\s/]*)?flash(?:$|[/:\s_-])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CostBreakdown:
    model: str
    pricing_tier: str
    fallback_used: bool
    is_peak: bool
    prompt_tokens: int
    cached_input_tokens: int
    uncached_input_tokens: int
    completion_tokens: int
    total_tokens: int
    input_rate_usd_per_m: float
    cached_input_rate_usd_per_m: float
    output_rate_usd_per_m: float
    usd_to_cny_rate: float
    cost_usd: float
    cost_cny: float


def to_beijing_time(at: datetime | None = None) -> datetime:
    if at is None:
        return datetime.now(BEIJING_TZ)
    if at.tzinfo is None:
        return at.replace(tzinfo=BEIJING_TZ)
    return at.astimezone(BEIJING_TZ)


def is_peak_time(at: datetime | None = None) -> bool:
    """Return True if `at` falls in Beijing Time workday peak windows (Mon-Fri 09-12, 14-18)."""
    bj = to_beijing_time(at)
    if bj.weekday() >= 5:
        return False
    return any(start <= bj.hour < end for start, end in PEAK_HOUR_WINDOWS)


def resolve_model_pricing(model: str | None) -> tuple[ModelPricing, bool]:
    """Match model name to DeepSeek V4 Pro / V4.1 Flash pricing; fall back to Flash if unmatched."""
    raw = (model or "").strip()
    if raw:
        if _PRO_MODEL_RE.search(raw):
            return PRICING_TABLE["pro"], False
        if _FLASH_MODEL_RE.search(raw):
            return PRICING_TABLE["flash"], False

    logger.warning(
        "Unmatched model %r for quota billing; falling back to %s pricing",
        raw,
        PRICING_TABLE["flash"].label,
    )
    return PRICING_TABLE["flash"], True


def calculate_cost(
    *,
    model: str | None,
    prompt_tokens: int,
    completion_tokens: int,
    cached_input_tokens: int = 0,
    at: datetime | None = None,
    usd_to_cny_rate: float = USD_TO_CNY_RATE,
) -> CostBreakdown:
    """Compute USD and CNY cost for one LLM call using DeepSeek peak/off-peak pricing."""
    p_tokens = max(0, int(prompt_tokens or 0))
    c_tokens = max(0, int(completion_tokens or 0))
    hit_tokens = min(p_tokens, max(0, int(cached_input_tokens or 0)))
    miss_tokens = p_tokens - hit_tokens

    pricing, fallback_used = resolve_model_pricing(model)
    peak = is_peak_time(at)
    time_mult = 1.0 if peak else OFF_PEAK_MULTIPLIER

    input_rate = pricing.input_peak_usd_per_m * time_mult
    cached_input_rate = input_rate * CACHE_HIT_INPUT_MULTIPLIER
    output_rate = pricing.output_peak_usd_per_m * time_mult

    input_cost_usd = (
        miss_tokens * input_rate + hit_tokens * cached_input_rate
    ) / TOKENS_PER_MILLION
    output_cost_usd = (c_tokens * output_rate) / TOKENS_PER_MILLION
    total_cost_usd = input_cost_usd + output_cost_usd
    rate = float(usd_to_cny_rate)
    total_cost_cny = total_cost_usd * rate

    return CostBreakdown(
        model=(model or "").strip(),
        pricing_tier=pricing.tier,
        fallback_used=fallback_used,
        is_peak=peak,
        prompt_tokens=p_tokens,
        cached_input_tokens=hit_tokens,
        uncached_input_tokens=miss_tokens,
        completion_tokens=c_tokens,
        total_tokens=p_tokens + c_tokens,
        input_rate_usd_per_m=input_rate,
        cached_input_rate_usd_per_m=cached_input_rate,
        output_rate_usd_per_m=output_rate,
        usd_to_cny_rate=rate,
        cost_usd=total_cost_usd,
        cost_cny=total_cost_cny,
    )


def calculate_web_search_cost(
    *,
    provider: str = "deepseek",
    cost_cny: float = SHARED_WEB_SEARCH_COST_CNY,
    at: datetime | None = None,
    usd_to_cny_rate: float = USD_TO_CNY_RATE,
) -> CostBreakdown:
    """Compute per-call CNY/USD cost for a shared web_search invocation."""
    peak = is_peak_time(at)
    rate = float(usd_to_cny_rate)
    safe_cny = max(0.0, float(cost_cny))
    safe_usd = safe_cny / rate if rate > 0 else 0.0
    provider_norm = (provider or "deepseek").strip().lower() or "deepseek"
    return CostBreakdown(
        model=f"web_search:{provider_norm}",
        pricing_tier="web_search",
        fallback_used=False,
        is_peak=peak,
        prompt_tokens=0,
        cached_input_tokens=0,
        uncached_input_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        input_rate_usd_per_m=0.0,
        cached_input_rate_usd_per_m=0.0,
        output_rate_usd_per_m=0.0,
        usd_to_cny_rate=rate,
        cost_usd=safe_usd,
        cost_cny=safe_cny,
    )
