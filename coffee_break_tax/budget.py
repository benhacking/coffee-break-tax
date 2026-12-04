"""Hard spending cap. Every call reserves its worst-case cost BEFORE it is sent."""
from __future__ import annotations


class BudgetExceeded(RuntimeError):
    pass


class Budget:
    def __init__(self, cap_usd: float | None) -> None:
        self.cap = cap_usd
        self.spent = 0.0
        self.reserved = 0.0
        self.exhausted = False

    def reserve(self, worst_case: float) -> float:
        """Reserve worst-case cost for one call. Raises BudgetExceeded if it could push us past the cap."""
        if self.cap is not None and self.spent + self.reserved + worst_case > self.cap + 1e-12:
            self.exhausted = True
            raise BudgetExceeded(
                f"budget cap ${self.cap:.2f} would be exceeded: spent ${self.spent:.4f}, "
                f"in flight ${self.reserved:.4f}, next call worst case ${worst_case:.4f}"
            )
        self.reserved += worst_case
        return worst_case

    def settle(self, reserved: float, actual: float) -> None:
        """Release the reservation and record what was actually spent."""
        self.reserved = max(self.reserved - reserved, 0.0)
        self.spent += actual
        if self.cap is not None and self.spent > self.cap + 1e-12:
            self.exhausted = True
            raise BudgetExceeded(f"actual spend ${self.spent:.4f} passed the cap ${self.cap:.2f}")
