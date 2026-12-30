"""MTIS2 — rebuilt trading system (Phase 2 package).

Three strategies, one shared risk gate, paper-first execution, additive journal.
No module in this package sends live orders by default.  Demo orders are only
possible through the explicit approval gate in ``mtis2.execution``.
"""

__version__ = "2.0.0-phase2"
