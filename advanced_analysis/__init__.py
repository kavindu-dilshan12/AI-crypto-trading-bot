"""Causal price-action / liquidity confluence analysis.

This package deliberately keeps advanced analysis separate from the core
indicator strategy.  By default it runs in OBSERVE mode so it can be compared
against paper results before it is allowed to block entries.
"""

from .engine import analyze, apply_to_decision

__all__ = ["analyze", "apply_to_decision"]
