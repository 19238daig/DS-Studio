"""Per-model price estimates for task cost accounting.

Prices are USD per million tokens (input, output). Only explicitly configured
PRICING_OVERRIDES are used. Unknown prices return None and remain unpriced;
provider invoices are the source of truth for real billing.
"""
from __future__ import annotations

import json

# No guessed model rates. Populate explicit, provider-verified overrides.
_DEFAULT_PRICES: dict[str, tuple[float, float]] = {}


def load_prices(settings) -> dict[str, tuple[float, float]]:
    prices = dict(_DEFAULT_PRICES)
    raw = getattr(settings, 'pricing_overrides', '') or ''
    if not raw.strip():
        return prices
    try:
        overrides = json.loads(raw)
    except (ValueError, TypeError):
        return prices
    if not isinstance(overrides, dict):
        return prices
    for model, value in overrides.items():
        if (isinstance(value, (list, tuple)) and len(value) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in value)):
            prices[str(model)] = (float(value[0]), float(value[1]))
    return prices


def price_for(settings, model: str) -> tuple[float, float] | None:
    return load_prices(settings).get(str(model or ''))


def estimate_cost(settings, model: str, input_tokens: int, output_tokens: int) -> float | None:
    prices = price_for(settings, model)
    if prices is None:
        return None
    input_price, output_price = prices
    return (input_tokens * input_price + output_tokens * output_price) / 1_000_000.0
