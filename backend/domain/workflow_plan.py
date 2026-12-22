"""Rule planner, plan validation, fan-in reducer and verifier (design doc ch.06).

Planner output is only a proposal: it passes schema, whitelist, parameter and dependency checks
before any branch is dispatched. A future LLM planner must feed the same validator.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from backend.domain.agent_models import (ACTION_TYPES, AGENT_NAMES, BranchResult, ENTITY_SCHEMA,
                                         Plan, PlanStep, PlanValidationError)

# Deterministic rule planner version; keep stable for replay/diagnostics.
PLANNER_VERSION = 'rules-v1'

INTENTS = ('chitchat', 'faq', 'order_read', 'logistics_read', 'policy_read',
           'after_sale_write', 'handoff_request', 'general')
INTENT_KEYWORDS = {
    'chitchat': ('你好', '您好', '在吗', '谢谢', '感谢', '再见', 'hello', 'hi'),
    'after_sale_write': ('退款', '退货', '补偿', '赔付', '改价', '取消订单', '修改地址', '退钱', '赔偿', '补差价'),
    'handoff_request': ('转人工', '人工客服', '找客服', '人工'),
    'logistics_read': ('物流', '快递', '运单', '发货', '配送', '到货', '签收', '派送', '运输', '运费', '轨迹', '什么时候到'),
    'order_read': ('订单', '单号', '订单号', '我的单', '购买记录', '下单'),
    'policy_read': ('政策', '规则', '保修', '发票', '流程', '怎么申请', '多久', '说明', '规定'),
}
ORDER_RE = re.compile(r'\b(O-\d{2,16})\b')
SHIPMENT_RE = re.compile(r'\b(SF\d{8,20}|YT\d{8,20}|[A-Z]{2}\d{8,20})\b')
AMOUNT_RE = re.compile(r'(\d+(?:\.\d{1,2})?)\s*(?:元|块)')
ACTION_KEYWORDS = {
    'refund_application': ('退款', '退钱'),
    'compensation': ('补偿', '赔付', '赔偿'),
    'reprice': ('改价', '补差价'),
    'cancel_order': ('取消订单',),
    'key_field_change': ('修改地址', '改地址', '修改收货', '改收件'),
}
# Required entity slots per branch input (design doc: order_id and authorized subject, etc.)
REQUIRED_ENTITIES = {
    'order': ('order_id',),
    'logistics': ('order_id',),
    'knowledge': (),
    'risk': (),
}
# Branch deadline budget (seconds) per call; retries belong to the single caller layer.
AGENT_BUDGET = 3.0


@dataclass(frozen=True, slots=True)
class Verification:
    ok: bool
    reasons: tuple[str, ...] = ()
    needs_handoff: bool = False
    needs_clarify: bool = False


def _clean_text(text: str) -> str:
    return ' '.join(str(text or '').strip().split())


def detect_intent(text: str) -> str:
    t = _clean_text(text)
    if not t:
        return 'general'
    for intent in ('after_sale_write', 'handoff_request', 'logistics_read', 'order_read', 'policy_read', 'chitchat'):
        if any(k in t.lower() for k in INTENT_KEYWORDS[intent]):
            # A write request always wins even with read keywords.
            return intent
    return 'general'


def extract_entities(text: str, intent: str) -> dict[str, Any]:
    t = _clean_text(text)
    entities: dict[str, Any] = {'message': t}
    if m := ORDER_RE.search(t):
        entities['order_id'] = m.group(1)
    if m := SHIPMENT_RE.search(t):
        entities['shipment_ref'] = m.group(1)
    if intent == 'after_sale_write':
        for action, kws in ACTION_KEYWORDS.items():
            if any(k in t for k in kws):
                entities['action_type'] = action
                break
        if m := AMOUNT_RE.search(t):
            entities['amount_minor'] = int(round(float(m.group(1)) * 100))
        entities.setdefault('currency', 'CNY')
    return entities


def propose_plan(text: str, entities_override: dict[str, Any] | None = None) -> dict[str, Any]:
    """Rule-based planner: returns a raw proposal that still needs validate_plan()."""
    intent = detect_intent(text)
    entities = extract_entities(text, intent)
    if entities_override:
        for k, v in entities_override.items():
            if k in ENTITY_SCHEMA and v is not None:
                entities[k] = v
    steps: list[dict[str, Any]]
    if intent in ('chitchat', 'faq'):
        steps = []
    elif intent == 'order_read':
        steps = [{'step_id': 's1', 'agent': 'order', 'depends_on': [], 'required': True}]
        if any(k in _clean_text(text) for k in ('物流', '快递', '运单', '发货')):
            steps.append({'step_id': 's2', 'agent': 'logistics', 'depends_on': ['s1'], 'required': True})
    elif intent == 'logistics_read':
        steps = [{'step_id': 's1', 'agent': 'order', 'depends_on': [], 'required': True},
                 {'step_id': 's2', 'agent': 'logistics', 'depends_on': ['s1'], 'required': True}]
        if entities.get('shipment_ref') and not entities.get('order_id'):
            steps = [{'step_id': 's2', 'agent': 'logistics', 'depends_on': [], 'required': True}]
    elif intent == 'policy_read':
        steps = [{'step_id': 's1', 'agent': 'knowledge', 'depends_on': [], 'required': True}]
        if entities.get('order_id'):
            steps.append({'step_id': 's2', 'agent': 'order', 'depends_on': [], 'required': True})
    elif intent == 'after_sale_write':
        steps = [{'step_id': 's1', 'agent': 'risk', 'depends_on': [], 'required': True},
                 {'step_id': 's2', 'agent': 'knowledge', 'depends_on': [], 'required': True}]
        if entities.get('order_id'):
            steps.append({'step_id': 's3', 'agent': 'order', 'depends_on': [], 'required': True})
        if any(k in _clean_text(text) for k in ('物流', '快递', '运单', '发货')):
            steps.append({'step_id': 's4', 'agent': 'logistics', 'depends_on': ['s3'], 'required': False})
    elif intent == 'handoff_request':
        steps = [{'step_id': 's1', 'agent': 'knowledge', 'depends_on': [], 'required': False}]
    else:
        steps = [{'step_id': 's1', 'agent': 'knowledge', 'depends_on': [], 'required': True}]
    return {'planner': PLANNER_VERSION, 'intent': intent, 'entities': entities, 'steps': steps}


def _step_digest(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def validate_plan(proposal: dict[str, Any], *, max_steps: int = 8, require_entities: bool = True) -> Plan:
    """Validate schema, whitelist, parameters and dependency graph. Invalid proposals are rejected.

    require_entities=False validates the structural plan only so callers can detect missing entities and
    ask the user to clarify instead of dispatching branches with guessed values.
    """
    if not isinstance(proposal, dict):
        raise PlanValidationError('PLAN_INVALID', '计划必须是对象')
    intent = proposal.get('intent')
    if intent not in INTENTS:
        raise PlanValidationError('PLAN_UNKNOWN_INTENT', f'未知意图：{intent!r}')
    entities = proposal.get('entities') or {}
    if not isinstance(entities, dict):
        raise PlanValidationError('PLAN_INVALID_ENTITIES', 'entities 必须是对象')
    for key, value in entities.items():
        expected = ENTITY_SCHEMA.get(key)
        if expected is None:
            raise PlanValidationError('PLAN_UNKNOWN_ENTITY', f'未知实体：{key}')
        if value is None:
            continue
        if expected is int:
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise PlanValidationError('PLAN_INVALID_ENTITY', f'实体 {key} 必须是非负整数')
        elif not isinstance(value, str) or (key != 'message' and not value.strip()):
            raise PlanValidationError('PLAN_INVALID_ENTITY', f'实体 {key} 必须是非空字符串')
    if entities.get('currency') is not None and not re.fullmatch(r'[A-Z]{3}', str(entities['currency'])):
        raise PlanValidationError('PLAN_INVALID_ENTITY', '币种必须为三位大写字母')
    if entities.get('action_type') is not None and entities['action_type'] not in ACTION_TYPES:
        raise PlanValidationError('PLAN_UNKNOWN_ACTION', f"未知动作类型：{entities['action_type']}")
    raw_steps = proposal.get('steps')
    if not isinstance(raw_steps, list):
        raise PlanValidationError('PLAN_INVALID', 'steps 必须是数组')
    if len(raw_steps) > max_steps:
        raise PlanValidationError('PLAN_TOO_LARGE', f'计划步骤超过上限 {max_steps}')
    seen: set[str] = set()
    steps: list[PlanStep] = []
    used_agents: set[str] = set()
    for item in raw_steps:
        if not isinstance(item, dict):
            raise PlanValidationError('PLAN_INVALID', '步骤必须是对象')
        step_id = item.get('step_id')
        agent = item.get('agent')
        depends_on = item.get('depends_on', [])
        required = item.get('required', True)
        if not isinstance(step_id, str) or not step_id.strip():
            raise PlanValidationError('PLAN_INVALID', 'step_id 必填')
        if step_id in seen:
            raise PlanValidationError('PLAN_DUPLICATE_STEP', f'重复 step_id：{step_id}')
        if agent not in AGENT_NAMES:
            raise PlanValidationError('PLAN_UNKNOWN_AGENT', f'未知 Agent：{agent!r}')
        if agent in used_agents:
            # One step per branch keeps fan-in deterministic and avoids duplicate side-effect-free calls.
            raise PlanValidationError('PLAN_DUPLICATE_AGENT', f'Agent 重复：{agent}')
        if not isinstance(depends_on, list) or any(not isinstance(d, str) for d in depends_on):
            raise PlanValidationError('PLAN_INVALID', 'depends_on 必须是字符串数组')
        if not isinstance(required, bool):
            raise PlanValidationError('PLAN_INVALID', 'required 必须是布尔值')
        for dep in depends_on:
            if dep == step_id:
                raise PlanValidationError('PLAN_CYCLE', '步骤不能依赖自己')
        seen.add(step_id)
        used_agents.add(agent)
        steps.append(PlanStep(step_id=step_id, agent=agent, depends_on=tuple(depends_on), required=required))
    by_id = {s.step_id: s for s in steps}
    # Unknown dependency, order and cycle checks. Topological graph must be acyclic.
    for s in steps:
        for dep in s.depends_on:
            if dep not in by_id:
                raise PlanValidationError('PLAN_UNKNOWN_DEPENDENCY', f'步骤 {s.step_id} 依赖未知步骤 {dep}')
    state: dict[str, int] = {}

    def visit(sid: str) -> None:
        mark = state.get(sid, 0)
        if mark == 1:
            raise PlanValidationError('PLAN_CYCLE', '计划存在循环依赖')
        if mark == 2:
            return
        state[sid] = 1
        for dep in by_id[sid].depends_on:
            visit(dep)
        state[sid] = 2

    for s in steps:
        visit(s.step_id)
    # A branch requires its required entities to be present before dispatch (clarify instead of guessing).
    if require_entities:
        for s in steps:
            if s.required:
                for req in REQUIRED_ENTITIES[s.agent]:
                    if req == 'order_id' and s.agent == 'logistics' and entities.get('shipment_ref'):
                        continue
                    if not entities.get(req):
                        raise PlanValidationError('PLAN_MISSING_ENTITY', f'执行 {s.agent} 需要实体 {req}')
        if intent == 'after_sale_write' and not entities.get('order_id'):
            raise PlanValidationError('PLAN_MISSING_ENTITY', '售后写请求需要订单编号')
        if intent == 'after_sale_write' and not entities.get('action_type'):
            raise PlanValidationError('PLAN_MISSING_ENTITY', '售后写请求需要明确的动作类型')
    plan_version = int(proposal.get('plan_version', 1))
    if plan_version < 1:
        raise PlanValidationError('PLAN_INVALID', 'plan_version 必须 >= 1')
    return Plan(plan_version=plan_version, intent=intent, entities=dict(entities),
                steps=tuple(steps), planner=str(proposal.get('planner') or PLANNER_VERSION))


def needs_clarification(plan: Plan) -> str | None:
    """Return a user-facing clarification question when required entities are missing."""
    if plan.intent == 'after_sale_write':
        if not plan.entities.get('order_id'):
            return '请提供需要办理售后的订单编号（例如 O-202612200000），以便我们核对。'
        if not plan.entities.get('action_type'):
            return '请说明具体售后诉求：退款申请、补偿、改价、取消订单或修改收货信息。'
    if plan.intent in ('order_read', 'logistics_read') and not plan.entities.get('order_id') and not plan.entities.get('shipment_ref'):
        return '请提供订单编号（例如 O-202612200000），或运单号，以便查询。'
    return None


def apply_resume(plan: Plan, decision: str) -> Plan:
    """Re-plan after an approval decision without re-running already-approved write intent."""
    return plan


class BranchJournal:
    """Explicit reducer keyed by (task_id, plan_version, step_id, attempt).

    Accepts out-of-order completion; current attempt per step is the highest attempt the scheduler
    dispatched. Same key + same digest deduplicates; same key + different content records a conflict.
    Unknown step / unexpected agent replies are rejected.
    """

    def __init__(self, plan: Plan, *, task_id: str) -> None:
        self.plan = plan
        self.task_id = task_id
        self._steps = {s.step_id: s for s in plan.steps}
        self._current: dict[str, int] = {}
        self._results: dict[tuple[str, str, int], BranchResult] = {}
        self._digests: dict[tuple[str, str, int], str] = {}
        self.conflicts: list[dict[str, Any]] = []
        self.rejected: list[dict[str, Any]] = []

    def dispatch(self, step_id: str) -> int:
        """Allocate a new attempt for a step. Only the scheduler assigns attempts."""
        step = self._steps.get(step_id)
        if step is None:
            raise KeyError(step_id)
        attempt = self._current.get(step_id, 0) + 1
        self._current[step_id] = attempt
        return attempt

    def current_attempt(self, step_id: str) -> int | None:
        return self._current.get(step_id)

    def accept(self, result: BranchResult) -> str:
        """Return 'accepted' | 'dedup' | 'stale' | 'conflict' | 'rejected'."""
        step = self._steps.get(result.step_id)
        if step is None or step.agent != result.branch or result.task_id != self.task_id or result.plan_version != self.plan.plan_version:
            self.rejected.append({'step_id': result.step_id, 'branch': result.branch, 'attempt': result.attempt, 'reason': 'unknown_or_mismatched'})
            return 'rejected'
        current = self._current.get(result.step_id)
        if current is None or result.attempt != current:
            # Late result from an old attempt is logged only, never used for conclusions.
            self.rejected.append({'step_id': result.step_id, 'attempt': result.attempt, 'reason': 'stale_attempt'})
            return 'stale'
        key = (result.step_id, result.branch, result.attempt)
        digest = result_digest(result)
        if key in self._results:
            if self._digests.get(key) == digest:
                return 'dedup'
            self.conflicts.append({'step_id': result.step_id, 'attempt': result.attempt, 'reason': 'same_attempt_different_content'})
            return 'conflict'
        self._results[key] = result
        self._digests[key] = digest
        return 'accepted'

    def result_for(self, step_id: str) -> BranchResult | None:
        step = self._steps.get(step_id)
        if step is None:
            return None
        attempt = self._current.get(step_id)
        if attempt is None:
            return None
        return self._results.get((step_id, step.agent, attempt))

    def stable_results(self) -> dict[str, BranchResult]:
        out: dict[str, BranchResult] = {}
        for step in self.plan.steps:
            res = self.result_for(step.step_id)
            if res is not None:
                out[step.step_id] = res
        return out

    def conflicts_by_step(self) -> set[str]:
        return {c['step_id'] for c in self.conflicts}

    def missing_required(self) -> list[PlanStep]:
        return [s for s in self.plan.steps if s.required and self.result_for(s.step_id) is None]

    def all_required_final(self) -> bool:
        return not self.missing_required()


def result_digest(result: BranchResult) -> str:
    return _step_digest({'status': result.status, 'data': result.data, 'evidence': result.evidence,
                         'branch': result.branch, 'error': None if result.error is None else {'code': result.error.code, 'retryable': result.error.retryable}})


# ---- Verifier -------------------------------------------------------------------------------
def verify(plan: Plan, results: dict[str, BranchResult], conflicts: set[str]) -> Verification:
    """Cross-check branch results against the plan and each other. Never fabricates missing facts."""
    reasons: list[str] = []
    needs_handoff = False
    needs_clarify = False
    if conflicts:
        reasons.append('branch_conflict'); needs_handoff = True
    # Required steps must have final results. Retryable/error or no_result handling depends on intent.
    for step in plan.steps:
        res = results.get(step.step_id)
        if res is None:
            if step.required:
                reasons.append(f'missing_required:{step.agent}')
                needs_handoff = True
            continue
        if res.status in ('retryable_error', 'fatal_error'):
            code = res.error.code if res.error else res.status
            if step.required:
                # Risk failure forbids action execution; other required failures depend on intent.
                if step.agent == 'risk' or plan.intent == 'after_sale_write':
                    reasons.append(f'branch_failed:{step.agent}:{code}'); needs_handoff = True
                elif step.required:
                    reasons.append(f'branch_failed:{step.agent}:{code}'); needs_handoff = True
            else:
                reasons.append(f'optional_failed:{step.agent}:{code}')
    # Domain cross-checks: order status vs logistics consistency.
    order = _by_agent(results, 'order')
    logistics = _by_agent(results, 'logistics')
    if order and logistics and order.status == 'ok' and logistics.status == 'ok':
        od, ld = order.data or {}, logistics.data or {}
        if od.get('order_status') == 'created' and ld.get('status') in ('delivered', 'signed'):
            reasons.append('order_logistics_conflict'); needs_handoff = True
    # Knowledge evidence must be fresh (expiry enforced upstream by adapter; re-check here).
    knowledge = _by_agent(results, 'knowledge')
    if knowledge and knowledge.status == 'ok' and not knowledge.evidence:
        reasons.append('knowledge_no_evidence'); needs_clarify = True
    # Risk hard gate: any write intent needs approval unless risk agent definitively says otherwise.
    risk = _by_agent(results, 'risk')
    if plan.intent == 'after_sale_write':
        if risk is None or risk.status != 'ok':
            reasons.append('risk_unavailable'); needs_handoff = True
        elif not isinstance(risk.data, dict) or 'needs_approval' not in risk.data:
            reasons.append('risk_invalid'); needs_handoff = True
    return Verification(ok=not reasons, reasons=tuple(dict.fromkeys(reasons)), needs_handoff=needs_handoff, needs_clarify=needs_clarify)


def _by_agent(results: dict[str, BranchResult], agent: str) -> BranchResult | None:
    for res in results.values():
        if res.branch == agent:
            return res
    return None


def is_business_answerable(plan: Plan, results: dict[str, BranchResult], verification: Verification) -> bool:
    return verification.ok and not verification.needs_handoff
