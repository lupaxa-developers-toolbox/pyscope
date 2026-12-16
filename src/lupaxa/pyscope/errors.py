"""Documented PyScope errors. Application exceptions stay attached when present."""

from __future__ import annotations


class PyScopeError(Exception):
    """Base error. ``code`` is the stable machine-readable classification."""

    code = "pyscope"


class DefinitionError(PyScopeError):
    """The policy declaration itself is invalid."""

    code = "definition"


class ConfigurationError(PyScopeError):
    """Configuration is missing, unknown, or contradictory."""

    code = "configuration"


class ScopeError(PyScopeError):
    """A scope could not be resolved or evicted safely."""

    code = "scope"


class ExecutionKeyError(PyScopeError):
    """An execution key could not be built."""

    code = "key"


class AdmissionRejected(PyScopeError):
    """Admission refused to run the operation."""

    code = "rejected"

    def __init__(self, message: str, *, decision: object = None) -> None:
        super().__init__(message)
        self.decision = decision


class QuotaExhausted(AdmissionRejected):
    """A quota has no remaining allowance."""

    code = "quota"


class RateLimited(AdmissionRejected):
    """A rate limit has no remaining capacity."""

    code = "rate-limit"


class CooldownActive(AdmissionRejected):
    """A cooldown has not elapsed."""

    code = "cooldown"


class ConcurrencyExhausted(AdmissionRejected):
    """No concurrency capacity is available."""

    code = "concurrency"


class QueueOverflow(AdmissionRejected):
    """A local queue cannot accept another invocation."""

    code = "queue-overflow"


class QueueExpired(AdmissionRejected):
    """A queued invocation waited longer than allowed."""

    code = "queue-expired"


class CircuitOpen(AdmissionRejected):
    """A circuit breaker is open."""

    code = "circuit-open"


class BudgetExhausted(AdmissionRejected):
    """A budget cannot cover the requested cost."""

    code = "budget"


class BudgetOverrun(PyScopeError):
    """Settlement exceeded the reservation and the overrun policy forbids it."""

    code = "budget-overrun"


class RetryExhausted(PyScopeError):
    """The retry policy stopped after its last attempt."""

    code = "retry-exhausted"

    def __init__(self, message: str, *, attempts: tuple[BaseException, ...] = ()) -> None:
        super().__init__(message)
        self.attempts = attempts


class TimeoutExceeded(PyScopeError):
    """A timeout or deadline was exceeded. The report says whether the operation is still running."""

    code = "timeout"

    def __init__(self, message: str, *, report: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.report = report or {}


class DeadlineExceeded(TimeoutExceeded):
    """The invocation deadline passed."""

    code = "deadline"


class Cancelled(PyScopeError):
    """A managed invocation was cancelled."""

    code = "cancelled"


class ConditionError(PyScopeError):
    """A condition predicate raised. This is not an ordinary false condition."""

    code = "condition"


class CostError(PyScopeError):
    """A cost or rate-limit cost could not be calculated."""

    code = "cost"


class DedupCycleError(PyScopeError):
    """An operation waited on its own deduplicated execution."""

    code = "dedup-cycle"


class ResourceError(PyScopeError):
    """Reservation or settlement could not be completed."""

    code = "resource"


class SettlementError(ResourceError):
    """A reservation was settled twice or was unknown."""

    code = "settlement"


class UnsupportedError(PyScopeError):
    """The requested execution model is not supported."""

    code = "unsupported"


class StateError(PyScopeError):
    """A state backend refused an operation."""

    code = "state"


class SimulationError(PyScopeError):
    """A simulation input or limit is invalid."""

    code = "simulation"


class ReplayError(PyScopeError):
    """A trace cannot be replayed with the information it contains."""

    code = "replay"


class ReportError(PyScopeError):
    """A report could not be read, merged, or written."""

    code = "report"


class ExtensionError(PyScopeError):
    """An extension is missing a required capability or failed."""

    code = "extension"


class HookError(PyScopeError):
    """A lifecycle hook failed and the hook policy is to raise."""

    code = "hook"


class Skipped(PyScopeError):
    """Admission skipped the operation. This is not an application failure."""

    code = "skipped"

    def __init__(self, message: str, *, decision: object = None) -> None:
        super().__init__(message)
        self.decision = decision


class Superseded(PyScopeError):
    """This invocation was replaced by a later debounced or throttled call."""

    code = "superseded"


ADMISSION_ERRORS: dict[str, type[AdmissionRejected]] = {
    "quota": QuotaExhausted,
    "rate-limit": RateLimited,
    "cooldown": CooldownActive,
    "concurrency": ConcurrencyExhausted,
    "queue": QueueOverflow,
    "queue-overflow": QueueOverflow,
    "queue-expired": QueueExpired,
    "circuit": CircuitOpen,
    "circuit-open": CircuitOpen,
    "budget": BudgetExhausted,
}
