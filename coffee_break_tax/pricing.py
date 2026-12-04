"""Turn normalised usage into dollars, using only the numbers in config/prices.yaml."""
from __future__ import annotations

from dataclasses import dataclass

from .schema import NormUsage

M = 1_000_000.0


@dataclass
class CostBreakdown:
    uncached_input: float
    cache_write_short: float
    cache_write_long: float
    cache_read: float
    output: float

    @property
    def total(self) -> float:
        return self.uncached_input + self.cache_write_short + self.cache_write_long + self.cache_read + self.output


class Pricer:
    def __init__(self, prices: dict) -> None:
        self.as_of = str(prices["as_of"])
        self.models = prices["models"]

    def rates(self, model_key: str) -> dict:
        return self.models[model_key]

    def cost(self, model_key: str, u: NormUsage) -> CostBreakdown:
        r = self.rates(model_key)
        return CostBreakdown(
            uncached_input=u.uncached_input_tokens * r["input"] / M,
            cache_write_short=u.cache_write_short * r["cache_write_short"] / M,
            cache_write_long=u.cache_write_long * r["cache_write_long"] / M,
            cache_read=u.cache_read_tokens * r["cache_read"] / M,
            output=u.output_tokens * r["output"] / M,
        )

    def source_urls(self, model_key: str) -> list:
        return list(self.models[model_key]["source_urls"])
