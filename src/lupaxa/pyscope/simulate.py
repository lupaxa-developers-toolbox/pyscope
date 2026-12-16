"""Simulate policies on a virtual clock. The application callable is not invoked.

Results are modelled behaviour. They are not a prediction of production performance.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from lupaxa.pyscope.clock import VirtualClock
from lupaxa.pyscope.errors import ReplayError, SimulationError
from lupaxa.pyscope.model import Context
from lupaxa.pyscope.policies import Policy
from lupaxa.pyscope.store import MemoryStore


@dataclass
class SimulationReport:
    """Counters from one modelled run. Unfinished invocations are listed, not hidden."""

    admitted: int = 0
    rejected: int = 0
    completed: int = 0
    unfinished: int = 0
    seed: int | None = None
    assumptions: tuple[str, ...] = ("Modelled workload. Application code was not called.",)
    rejections: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-friendly report. It does not rank policies."""
        return {
            "format": 1,
            "admitted": self.admitted,
            "rejected": self.rejected,
            "completed": self.completed,
            "unfinished": self.unfinished,
            "seed": self.seed,
            "assumptions": self.assumptions,
            "rejections": self.rejections,
        }


class Simulator:
    """Run a workload against a copy of the policies and a private store."""

    def __init__(self, policy: Policy, *, seed: int = 0) -> None:
        self.policy = policy
        self.seed = seed
        self.random = random.Random(seed)
        self.clock = VirtualClock()
        self.store = MemoryStore()

    def run(self, *, invocations: int, duration: float | None = None, distribution: str = "fixed", rate: float = 1) -> SimulationReport:
        """Admit ``invocations`` arrivals. Each admitted call then completes after a modelled duration of zero unless set later."""
        if invocations < 0:
            raise SimulationError("Invocation count cannot be negative.")
        report = SimulationReport(seed=self.seed)
        arrivals = _arrivals(self.random, invocations, distribution, rate)
        leaves = self.policy.flatten()
        for stamp in arrivals:
            if duration is not None and stamp > duration:
                report.unfinished += 1
                continue
            self.clock.advance_to(stamp)
            ctx = Context(invocation_id=f"sim-{report.admitted + report.rejected}", operation="simulated", arguments={}, clock=self.clock)
            allowed = True
            reason = ""
            with self.store.lock():
                for leaf in leaves:
                    ctx.scope_key = "simulation"
                    decision = leaf.admit(ctx, self.store)
                    if decision.kind != "allow":
                        allowed = False
                        reason = leaf.category
                        self.store.rollback(ctx.invocation_id)
                        break
                    leaf.reserve(ctx, self.store)
                if allowed:
                    for leaf in leaves:
                        ctx.scope_key = "simulation"
                        ctx.primary_ok = True
                        leaf.finish(ctx, self.store, ok=True)
                    self.store.commit(ctx.invocation_id)
            if allowed:
                report.admitted += 1
                report.completed += 1
            else:
                report.rejected += 1
                report.rejections[reason] = report.rejections.get(reason, 0) + 1
        return report


def compare(policies: dict[str, Policy], *, invocations: int, seed: int = 0, distribution: str = "fixed", rate: float = 1) -> dict[str, object]:
    """Run the same arrival pattern against each policy. No policy is declared the winner."""
    reports = {}
    for name, policy in policies.items():
        reports[name] = Simulator(policy, seed=seed).run(invocations=invocations, distribution=distribution, rate=rate).as_dict()
    return {"format": 1, "seed": seed, "note": "Comparison only. A single metric does not make a policy universally better.", "reports": reports}


def calibrate(policy: Policy, *, parameter: str, values: tuple[int, ...], invocations: int, seed: int = 0) -> dict[str, object]:
    """Try parameter values. Nothing is written back onto the live policy."""
    candidates = []
    for value in values:
        trial = _replace(policy, parameter, value)
        report = Simulator(trial, seed=seed).run(invocations=invocations)
        candidates.append({"value": value, "admitted": report.admitted, "rejected": report.rejected})
    return {"format": 1, "applied": False, "candidates": candidates, "assumptions": ("Modelled. Not applied to a live application.",)}


def replay(events: list[dict[str, object]], policy: Policy, *, outcome_model: str | None = None) -> SimulationReport:
    """Replay recorded arrivals. Missing outcomes are not invented."""
    report = SimulationReport()
    clock = VirtualClock()
    store = MemoryStore()
    for event in events:
        if "at" not in event:
            raise ReplayError("A replay event is missing its timestamp.")
        if "outcome" not in event and outcome_model is None:
            raise ReplayError("This event has no recorded outcome. Pass an explicit outcome model. PyScope will not invent one.")
        stamp = event["at"]
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            raise ReplayError("Replay timestamps must be numbers.")
        clock.advance_to(float(stamp))
        ctx = Context(invocation_id=str(event.get("invocation", "replay")), operation=str(event.get("operation", "replay")), arguments={}, clock=clock)
        allowed = True
        with store.lock():
            for leaf in policy.flatten():
                ctx.scope_key = "replay"
                decision = leaf.admit(ctx, store)
                if decision.kind != "allow":
                    allowed = False
                    store.rollback(ctx.invocation_id)
                    break
                leaf.reserve(ctx, store)
            if allowed:
                ok = event.get("outcome", outcome_model) == "success"
                ctx.primary_ok = bool(ok)
                for leaf in policy.flatten():
                    leaf.finish(ctx, store, ok=bool(ok))
                store.commit(ctx.invocation_id)
        if allowed:
            report.admitted += 1
            report.completed += 1
        else:
            report.rejected += 1
    report.assumptions = ("Replay used recorded or explicitly modelled outcomes. Application code was not called.",)
    return report


def _arrivals(randomiser: random.Random, count: int, distribution: str, rate: float) -> list[float]:
    if distribution == "fixed":
        step = 1 / rate if rate else 1
        return [index * step for index in range(count)]
    if distribution in {"random", "poisson"}:
        stamp = 0.0
        arrivals: list[float] = []
        for _ in range(count):
            gap = randomiser.expovariate(rate) if rate else 1
            stamp += gap
            arrivals.append(stamp)
        return arrivals
    raise SimulationError(f"Unknown distribution {distribution!r}.")


def _replace(policy: Policy, parameter: str, value: int) -> Policy:
    leaves = []
    for leaf in policy.flatten():
        if hasattr(leaf, parameter):
            copied = type(leaf)(**{**leaf.__dict__, parameter: value})
            leaves.append(copied)
        else:
            leaves.append(leaf)
    if not leaves:
        raise SimulationError("There is no policy to calibrate.")
    if len(leaves) == 1:
        return leaves[0]
    group = leaves[0]
    for leaf in leaves[1:]:
        group = group & leaf
    return group
