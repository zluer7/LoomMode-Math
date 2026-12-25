class WorkflowError(ValueError):
    """Fail closed without retrying unknown side effects."""


class ReadOnlyHandoffUnavailable(WorkflowError):
    """A correlated transient terminal left no tool effects or usable result."""

    def __init__(self, context_ref, observation, prior_retry):
        super().__init__('Read-only role unavailable after a confirmed transient service failure')
        self.context_ref = context_ref
        self.safe_observation = observation
        self.prior_retry = prior_retry


class OutputProblem(WorkflowError):
    """A completed, known-effect turn needs material correction, never replay."""

    def __init__(self, reason, raw, context_ref, metadata=None):
        super().__init__(reason)
        self.raw, self.context_ref, self.metadata = raw, context_ref, metadata


class MediationOutputRejected(WorkflowError):
    """Retain the original finding without recursive arbitration."""


class HandoffTreatmentRejected(WorkflowError):
    """The proposed alternate route is inadmissible before any application."""


class HostOperationBlocked(WorkflowError):
    """A Host operation has evidence fit for internal decision, not a role verdict."""

    def __init__(self, operation, reason, effects, *, facts=None):
        super().__init__(reason)
        self.operation = operation
        self.reason = reason
        self.effects = effects
        self.facts = facts or {}
