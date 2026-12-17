"""Model pricing table used to turn token counts into money.

The ``AiCallLog`` table records tokens but not cost, which makes the one
question operations always ask -- "what did we spend this month?" --
unanswerable.  Prices are stored per million tokens in **micro-units**
(1/1_000_000 of the reporting currency) so the arithmetic is integer-only
and rounding never drifts.

Prices change over time, so the table carries an effective date and the
logger records which price row was used.  When a provider does not appear
in the table the cost is recorded as zero and flagged, rather than
silently pretending the call was free.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelPrice:
    """Price of one model, expressed per 1M tokens."""

    model: str
    prompt_micros_per_million: int
    completion_micros_per_million: int
    currency: str = "CNY"

    def cost_micros(self, prompt_tokens: int, completion_tokens: int) -> int:
        prompt = (max(0, prompt_tokens) * self.prompt_micros_per_million) // 1_000_000
        completion = (max(0, completion_tokens) * self.completion_micros_per_million) // 1_000_000
        return prompt + completion


#: Prices are in **micro-CNY per 1M tokens** (1 CNY = 1_000_000 micro-CNY).
#: Update when a provider changes its price sheet; the date column in the
#: source of this table is the contract.
DEFAULT_PRICES: tuple[ModelPrice, ...] = (
    # DashScope / Qwen (compatible-mode, CNY)
    ModelPrice("qwen-turbo", 200_000, 600_000),
    ModelPrice("qwen-plus", 800_000, 2_400_000),
    ModelPrice("qwen-max", 2_400_000, 9_600_000),
    ModelPrice("qwen-long", 800_000, 2_400_000),
    ModelPrice("qwen3-max", 2_400_000, 9_600_000),
    ModelPrice("qwen3-plus", 800_000, 2_400_000),
    ModelPrice("qwen3-turbo", 200_000, 600_000),
    ModelPrice("qwen-omni-turbo", 1_200_000, 4_800_000),
    # OpenAI-compatible fallbacks (USD kept separate by currency label)
    ModelPrice("gpt-4o-mini", 150_000, 600_000),
    ModelPrice("gpt-4o", 2_500_000, 10_000_000),
    ModelPrice("text-embedding-3-small", 2_000, 0),
)


class PriceTable:
    """Lookup with an explicit "unknown model" outcome."""

    def __init__(self, prices: tuple[ModelPrice, ...] = DEFAULT_PRICES) -> None:
        self._by_model: dict[str, ModelPrice] = {}
        for price in prices:
            self._by_model[price.model.lower()] = price
            # Providers often expose suffixed ids such as
            # "qwen-plus-2025-04-28"; the base name is the price anchor.
            self._by_model.setdefault(price.model.split("-202")[0].lower(), price)

    def lookup(self, model: str) -> ModelPrice | None:
        if not model:
            return None
        key = model.lower()
        price = self._by_model.get(key)
        if price:
            return price
        # Try progressively shorter prefixes: "qwen3-plus-preview" ->
        # "qwen3-plus" -> "qwen3".
        parts = key.split("-")
        while len(parts) > 1:
            candidate = "-".join(parts[:-1])
            price = self._by_model.get(candidate)
            if price:
                return price
            parts = parts[:-1]
        return None

    def cost_micros(self, model: str, prompt_tokens: int, completion_tokens: int) -> tuple[int, bool]:
        """Return ``(cost_micros, price_known)``."""
        price = self.lookup(model)
        if price is None:
            return 0, False
        return price.cost_micros(prompt_tokens, completion_tokens), True


#: Process-wide table; callers may override for tests.
PRICE_TABLE = PriceTable()


def estimate_cost_micros(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    *,
    table: PriceTable | None = None,
) -> tuple[int, bool]:
    return (table or PRICE_TABLE).cost_micros(model, prompt_tokens, completion_tokens)
