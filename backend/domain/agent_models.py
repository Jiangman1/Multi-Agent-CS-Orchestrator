"""Agent layer contracts (design doc ch.06 / OpenAPI StepView / agent_runs).

All branch agents are read-only. No agent holds write credentials or may call ActionPort.
The orchestrator owns plan validation, scheduling, merge and verification.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

AGENT_NAMES = ('order', 'logistics', 'knowledge', 'risk')

# Design doc ch.06 branch status vocabulary (matches agent_runs.status CHECK in 001_init.sql).
BRANCH_STATUSES = ('queued', 'running', 'ok', 'no_result', 'retryable_error', 'fatal_error', 'partial')

# OpenAPI StepView branch names equal the four read-only domain agents.
TERMINAL_BRANCH = ('ok', 'no_result', 'fatal_error', 'partial')


@dataclass(frozen=True, slots=True)
class BranchInput:
    """Uniform branch input. Relations keys are validated by the scheduler, never parsed from raw chat."""
    task_id: str
    thread_id: str
    tenant_id: str
    trace_id: str
    plan_version: int
    step_id: str
    attempt: int
    intent: str
    entities: dict[str, Any] = field(default_factory=dict)
    deadline: float | None = None

    def for_agent(self, agent: str) -> 'BranchInput':
        """Return the same input unchanged; the registry dispatches by declared agent name."""
        return self

    def key(self) -> tuple[str, int, str, int]:
        return (self.task_id, self.plan_version, self.step_id, self.attempt)


@dataclass(slots=True)
class BranchError:
    code: str
    retryable: bool
    message: str = ''


@dataclass(slots=True)
class BranchResult:
    """Uniform branch output. ok/no_result/partial require data/evidence; errors carry code+retryable."""
    task_id: str
    plan_version: int
    step_id: str
    attempt: int
    branch: str
    status: str
    data: Any = None
    evidence: list[dict[str, Any]] = field(default_factory=list)
    observed_at: str | None = None
    error: BranchError | None = None

    def key(self) -> tuple[str, int, str, int]:
        return (self.task_id, self.plan_version, self.step_id, self.attempt)

    def to_dict(self) -> dict[str, Any]:
        return {
            'task_id': self.task_id,
            'plan_version': self.plan_version,
            'step_id': self.step_id,
            'attempt': self.attempt,
            'branch': self.branch,
            'status': self.status,
            'data': self.data,
            'evidence': list(self.evidence),
            'observed_at': self.observed_at,
            'error': None if self.error is None else {'code': self.error.code, 'retryable': self.error.retryable, 'message': self.error.message},
        }


@dataclass(frozen=True, slots=True)
class PlanStep:
    step_id: str
    agent: str
    depends_on: tuple[str, ...] = ()
    required: bool = True


@dataclass(frozen=True, slots=True)
class Plan:
    plan_version: int
    intent: str
    entities: dict[str, Any]
    steps: tuple[PlanStep, ...]
    planner: str = 'rules'

    def step_ids(self) -> tuple[str, ...]:
        return tuple(s.step_id for s in self.steps)


@dataclass(slots=True)
class PlanValidationError(ValueError):
    code: str
    message: str

    def __str__(self) -> str:  # pragma: no cover - tiny
        return f'{self.code}: {self.message}'


# Entity slots used by the rule planner and domain agents. Unknown keys are rejected by validation.
ENTITY_SCHEMA: dict[str, str] = {
    'message': str,
    'order_id': str,
    'shipment_ref': str,
    'amount_minor': int,
    'currency': str,
    'action_type': str,
    'policy_version': str,
    'department': str,
    'user_ref': str,
}

ACTION_TYPES = ('refund_application', 'compensation', 'reprice', 'cancel_order', 'key_field_change')
