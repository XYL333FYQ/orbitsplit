"""Pure payment logic: stroop-exact split math and an agent budget policy.

No network code lives here, so every rule is unit-testable offline.
Amounts are integer stroops (1 XLM = 10,000,000 stroops) end to end;
floats never touch money.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

STROOPS_PER_XLM = 10_000_000


def xlm_to_stroops(amount: str) -> int:
    """Parse a decimal XLM string into integer stroops, rejecting >7 dp."""
    text = amount.strip()
    if not text or text.startswith("-"):
        raise ValueError(f"invalid amount: {amount!r}")
    whole, dot, frac = text.partition(".")
    if not whole.isdigit() or (dot and not frac.isdigit()):
        raise ValueError(f"invalid amount: {amount!r}")
    if len(frac) > 7:
        raise ValueError(f"amount has more than 7 decimal places: {amount!r}")
    return int(whole) * STROOPS_PER_XLM + int((frac + "0000000")[:7] or 0)


def stroops_to_xlm(stroops: int) -> str:
    """Format integer stroops as the decimal string Horizon/SDK expects."""
    if stroops < 0:
        raise ValueError("stroops cannot be negative")
    whole, frac = divmod(stroops, STROOPS_PER_XLM)
    return f"{whole}.{frac:07d}".rstrip("0").rstrip(".") or "0"


def split_stroops(total_stroops: int, weights_bps: list[int]) -> list[int]:
    """Split ``total_stroops`` by basis-point weights, exactly.

    Weights must sum to 10,000. Rounding remainder goes to the first
    recipient, so the parts always sum back to the total — an atomic
    multi-operation Stellar transaction then moves precisely the
    invoiced amount, never a stroop more or less.
    """
    if total_stroops <= 0:
        raise ValueError("total must be positive")
    if not weights_bps or sum(weights_bps) != 10_000:
        raise ValueError("weights must be non-empty and sum to 10000 bps")
    if any(w < 0 for w in weights_bps):
        raise ValueError("weights cannot be negative")
    parts = [total_stroops * w // 10_000 for w in weights_bps]
    parts[0] += total_stroops - sum(parts)
    return parts


def invoice_memo_hash(invoice_id: str) -> bytes:
    """32-byte memo hash binding an on-chain payment to one invoice."""
    if not invoice_id:
        raise ValueError("invoice_id must not be empty")
    return hashlib.sha256(f"orbitsplit:{invoice_id}".encode()).digest()


class PolicyViolation(Exception):
    """Raised when a payment would break the agent's budget policy."""


@dataclass
class BudgetPolicy:
    """Guardrails for an autonomous agent spending from its own wallet.

    - ``max_per_payment_stroops``: hard cap on any single payment.
    - ``max_total_stroops``: hard cap across the policy's lifetime
      (persist ``spent_stroops`` between runs for a daily budget).
    - ``allowlist``: if non-empty, only these destinations may be paid.
    """

    max_per_payment_stroops: int
    max_total_stroops: int
    allowlist: frozenset[str] = field(default_factory=frozenset)
    spent_stroops: int = 0

    def check(self, destination: str, amount_stroops: int) -> None:
        if amount_stroops <= 0:
            raise PolicyViolation("amount must be positive")
        if amount_stroops > self.max_per_payment_stroops:
            raise PolicyViolation(
                f"payment {amount_stroops} stroops exceeds per-payment cap "
                f"{self.max_per_payment_stroops}"
            )
        if self.spent_stroops + amount_stroops > self.max_total_stroops:
            raise PolicyViolation(
                f"payment would exceed total budget {self.max_total_stroops} "
                f"stroops (already spent {self.spent_stroops})"
            )
        if self.allowlist and destination not in self.allowlist:
            raise PolicyViolation(f"destination {destination} is not allowlisted")

    def check_split(self, destinations: list[str], parts_stroops: list[int]) -> None:
        if len(destinations) != len(parts_stroops):
            raise PolicyViolation("destinations/parts length mismatch")
        total = sum(parts_stroops)
        # The cap applies to the whole invoice, not per leg, so an agent
        # cannot dodge the limit by splitting one payment into many.
        if total > self.max_per_payment_stroops:
            raise PolicyViolation(
                f"split total {total} stroops exceeds per-payment cap "
                f"{self.max_per_payment_stroops}"
            )
        if self.spent_stroops + total > self.max_total_stroops:
            raise PolicyViolation("split would exceed total budget")
        for dest in destinations:
            if self.allowlist and dest not in self.allowlist:
                raise PolicyViolation(f"destination {dest} is not allowlisted")

    def record(self, amount_stroops: int) -> None:
        self.spent_stroops += amount_stroops
