"""Exp06 dynamic overbooking policy (course extension — the paper has its own
contention-aware mechanisms; this is NOT claimed as novel).

Every `period_s` the controller computes a new admission ratio r ∈ [r_min, r_max]
and sets the queue-proxy ResourceBreaker capacity to round(r * B) MiB through
the F1 admin API (`PUT :8022/sp-capacity?units=`). No KService patch → no new
Revision. Already admitted requests are never cancelled (breaker semantics).

Rule (thresholds frozen after an independent pilot, see exp06 config):
  (guard="projected_peak", optimisation experiment opt03 only: an increase is additionally
   allowed only if max(peak usage of the last `peak_windows` windows) * (r+step_up)/r
   <= projected_peak_max, i.e. the recent peak, scaled to the new admission ratio,
   would still fit. Default guard="ewma" is the original rule.)
  * OOM/restart observed in the window, or usage EWMA > high  → r -= step_down (immediate)
  * usage EWMA < low AND queue pressure for `need_windows` consecutive windows
    AND cooldown elapsed                                       → r += step_up
  * otherwise keep r.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class PolicyConfig:
    budget_mib: float                 # B
    r_init: float = 1.0
    r_min: float = 1.0
    r_max: float = 3.0
    step_up: float = 0.25
    step_down: float = 0.5
    low: float = 0.60                 # usage fraction of the outer memory limit
    high: float = 0.80
    need_windows: int = 3
    cooldown_windows: int = 2         # windows to wait after any change before increasing
    ewma_alpha: float = 0.5
    period_s: float = 5.0
    guard: str = "ewma"               # "ewma" (original) | "projected_peak" (opt03 v2)
    projected_peak_max: float = 0.85
    peak_windows: int = 6


@dataclass
class PolicyState:
    r: float
    ewma: float | None = None
    pressure_streak: int = 0
    since_change: int = 10**9
    peaks: list = field(default_factory=list)
    history: list = field(default_factory=list)


class DynamicOverbooking:
    def __init__(self, cfg: PolicyConfig):
        if not (cfg.r_min <= cfg.r_init <= cfg.r_max):
            raise ValueError("r_init outside [r_min, r_max]")
        if not (0 < cfg.low < cfg.high <= 1.0):
            raise ValueError("need 0 < low < high <= 1")
        self.cfg = cfg
        self.st = PolicyState(r=cfg.r_init)

    def cap_units(self) -> int:
        return max(1, int(round(self.st.r * self.cfg.budget_mib)))

    def step(self, t: float, usage_frac: float, queue_pressure: bool, oom_or_restart: bool,
             window_peak_frac: float | None = None) -> dict:
        """One decision. usage_frac = memory.current / outer memory limit.
        queue_pressure = requests waiting in the breaker (inflight > running) during the window."""
        c, s = self.cfg, self.st
        s.ewma = usage_frac if s.ewma is None else c.ewma_alpha * usage_frac + (1 - c.ewma_alpha) * s.ewma
        s.pressure_streak = s.pressure_streak + 1 if (queue_pressure and s.ewma < c.low) else 0
        s.since_change += 1
        s.peaks = (s.peaks + [usage_frac if window_peak_frac is None else window_peak_frac])[-c.peak_windows:]
        projected = max(s.peaks) * (s.r + c.step_up) / s.r
        old, reason = s.r, "hold"
        if oom_or_restart:
            s.r, reason = max(c.r_min, s.r - c.step_down), "oom_or_restart"
        elif s.ewma > c.high:
            s.r, reason = max(c.r_min, s.r - c.step_down), "usage_high"
        elif s.pressure_streak >= c.need_windows and s.since_change > c.cooldown_windows:
            if c.guard == "projected_peak" and projected > c.projected_peak_max:
                reason = "raise_blocked_projected_peak"
            else:
                s.r, reason = min(c.r_max, s.r + c.step_up), "low_usage_with_queue_pressure"
                s.pressure_streak = 0
        s.r = round(s.r, 6)
        if s.r != old:
            s.since_change = 0
        elif reason not in ("hold", "raise_blocked_projected_peak"):
            reason += "_at_bound"
        rec = {"t": t, "usage_frac": usage_frac, "ewma": s.ewma, "queue_pressure": queue_pressure,
               "oom_or_restart": oom_or_restart, "window_peak_frac": window_peak_frac,
               "projected_peak": projected, "guard": c.guard, "r_old": old, "r_new": s.r, "cap_units": self.cap_units(),
               "reason": reason}
        s.history.append(rec)
        return rec
