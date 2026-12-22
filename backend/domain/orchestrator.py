"""Read-only rule orchestrator implementing OrchestratorPort with the Agent layer.

Flow: propose plan -> validate -> clarify if missing entities -> schedule branches in dependency order
(per-branch deadline) -> fan-in via BranchJournal -> verify -> compose answer or hand off.
Write (after_sale) requests never execute money actions here: they end in a handoff/approval-required
projection handled by the Worker/business layer. Agents are read-only and receive no ActionPort.
"""
from __future__ import annotations

import time
from typing import Any

from backend.domain.agent_models import AGENT_NAMES, BranchInput, BranchResult, Plan
from backend.domain.agents import AgentRegistry
from backend.domain.errors import DomainError
from backend.domain.workflow_plan import (AGENT_BUDGET, BranchJournal, needs_clarification,
                                          propose_plan, validate_plan, verify, PlanValidationError)


class AgentOrchestrator:
    """Default read-only orchestrator. Deterministic rules planner + four read-only agents."""

    def __init__(self, registry: AgentRegistry, *, planner=None, clock=None):
        if not isinstance(registry, AgentRegistry):
            raise TypeError('registry 必须是 AgentRegistry')
        self.registry = registry
        self.planner = planner or propose_plan
        self.clock = clock

    async def run(self, task: dict[str, Any]) -> dict[str, Any]:
        text = str(task.get('message') or '')
        task_id = str(task.get('task_id') or '')
        tenant_id = str(task.get('tenant_id') or '')
        thread_id = str(task.get('thread_id') or '')
        trace_id = str(task.get('trace_id') or '')
        if not task_id or not tenant_id:
            raise DomainError('INVALID_TASK', '任务缺少标识或租户', 422, False)

        proposal = self.planner(text)
        try:
            plan = validate_plan(proposal, require_entities=False)
        except PlanValidationError as exc:
            return self._handoff(task, plan=None, reason=f'PLAN_INVALID:{exc.code}',
                                 answer='当前请求未能被安全解析，已为您转接人工客服进一步处理。')

        clarify = needs_clarification(plan)
        if clarify is not None:
            return {'status': 'completed', 'resolution': 'needs_info', 'answer': clarify, 'evidence': []}
        # Structural validation passed and all required entities present; re-validate strictly to guard regressions.
        validate_plan(proposal, require_entities=True)

        if not plan.steps:
            # Greeting / FAQ without evidence: safe non-committal reply, or handoff when a human is requested.
            if plan.intent == 'handoff_request':
                return self._handoff(task, plan=plan, reason='CUSTOMER_REQUESTED_HUMAN',
                                     answer='已为您转接人工客服，请稍候。')
            if plan.intent == 'chitchat':
                return {'status': 'completed', 'resolution': 'answered', 'evidence': [],
                        'answer': '您好，这里是云桥电商智能客服。请告诉我需要查询的订单、物流或售后问题。'}
            return self._handoff(task, plan=plan, reason='NO_EVIDENCE',
                                 answer='暂未检索到可确认的说明，已为您转接人工客服进一步核实。')
        if plan.intent == 'handoff_request':
            return self._handoff(task, plan=plan, reason='CUSTOMER_REQUESTED_HUMAN',
                                 answer='已为您转接人工客服，请稍候。')

        journal = BranchJournal(plan, task_id=task_id)
        results = await self._execute_plan(plan, journal, task_id=task_id, tenant_id=tenant_id,
                                           thread_id=thread_id, trace_id=trace_id)
        verification = verify(plan, results, journal.conflicts_by_step())
        branches = self._branches_projection(plan, journal)

        if verification.needs_handoff or verification.needs_clarify:
            if verification.needs_clarify and not verification.needs_handoff:
                return {'status': 'completed', 'resolution': 'needs_info', 'evidence': [],
                        'answer': '暂未找到可确认的政策依据，请补充说明或转人工客服核实。', 'branches': branches}
            out = self._handoff(task, plan=plan, reason=';'.join(verification.reasons) or 'VERIFY_FAILED',
                                answer='该请求涉及需要人工核实的内容，已为您转接人工客服。')
            out['branches'] = branches
            return out

        if plan.intent == 'after_sale_write':
            # Never executes a write. A risk-cleared after-sale intent must still go through the approval/action path.
            out = self._handoff(task, plan=plan, reason='APPROVAL_REQUIRED',
                                answer='您的售后申请需经人工审核后处理，是否受理及结果以审核与业务回执为准。')
            out['branches'] = branches
            return out
        out = self._compose(plan, results)
        out['branches'] = branches
        return out

    def _branches_projection(self, plan: Plan, journal: BranchJournal) -> list[dict[str, Any]]:
        """OpenAPI StepView projection for UI progress; internal attempts/conflicts are not exposed."""
        out: list[dict[str, Any]] = []
        for step in plan.steps:
            res = journal.result_for(step.step_id)
            if res is None:
                continue
            out.append({'step_id': step.step_id, 'branch': res.branch, 'status': res.status,
                        'plan_version': plan.plan_version, 'attempt': res.attempt,
                        'error_code': (res.error.code if res.error else None),
                        'observed_at': res.observed_at})
        return out

    async def resume(self, task: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
        """Read-only orchestrator has no persistent graph; recovery is handled by the Worker's approval path."""
        raise DomainError('ENGINE_NOT_CONFIGURED', '未配置持久化图执行器', 503, False)

    async def aclose(self) -> None:
        return None

    async def _execute_plan(self, plan: Plan, journal: BranchJournal, *, task_id: str, tenant_id: str,
                            thread_id: str, trace_id: str) -> dict[str, BranchResult]:
        """Run steps in dependency order; independent steps run concurrently. Required failure stops dependents."""
        remaining = list(plan.steps)
        while remaining:
            ready = [s for s in remaining if all(self._done(journal, d) for d in s.depends_on)]
            if not ready:
                # Dependencies unsatisfied (not expected after validation unless a previous step failed twice).
                for s in remaining:
                    if journal.result_for(s.step_id) is None:
                        attempt = journal.dispatch(s.step_id)
                        inp = self._input(plan, s.step_id, attempt, task_id, tenant_id, thread_id, trace_id)
                        journal.accept(self._fatal(inp, s.agent, 'DEPENDENCY_FAILED'))
                break
            dispatched = []
            for step in ready:
                if not self._dependents_ok(journal, step.depends_on):
                    # A required dependency failed terminally: mark this step as blocked, no call.
                    attempt = journal.dispatch(step.step_id)
                    inp = self._input(plan, step.step_id, attempt, task_id, tenant_id, thread_id, trace_id)
                    journal.accept(self._fatal(inp, step.agent, 'DEPENDENCY_FAILED'))
                    remaining.remove(step)
                    continue
                attempt = journal.dispatch(step.step_id)
                inp = self._input(plan, step.step_id, attempt, task_id, tenant_id, thread_id, trace_id)
                dispatched.append((step, attempt, inp))
            if not dispatched:
                continue
            # Run this wave concurrently, but cancel nothing; results merge by explicit key.
            gathered = await self._gather(dispatched)
            for step, attempt, result in gathered:
                journal.accept(result)
                if result.status in ('retryable_error', 'fatal_error') and attempt < 2 and step.required:
                    # One retry per required step with a new attempt number, bounded by the caller-owned budget.
                    attempt2 = journal.dispatch(step.step_id)
                    inp2 = self._input(plan, step.step_id, attempt2, task_id, tenant_id, thread_id, trace_id)
                    result2 = await self.registry.run(step.agent, inp2)
                    if result2.status == 'ok' or attempt2 >= 2:
                        journal.accept(result2)
            done_ids = {s.step_id for s, _attempt, _inp in dispatched}
            remaining = [s for s in remaining if s.step_id not in done_ids]
        return journal.stable_results()

    async def _gather(self, dispatched):
        # Same agent cannot be in two steps of a plan (validator), so results are keyed by step lookup.
        import asyncio
        tasks = [self.registry.run(step.agent, inp) for step, _attempt, inp in dispatched]
        outs = await asyncio.gather(*tasks)
        return [(step, attempt, out) for (step, attempt, _inp), out in zip(dispatched, outs)]

    def _input(self, plan: Plan, step_id: str, attempt: int, task_id: str, tenant_id: str,
               thread_id: str, trace_id: str) -> BranchInput:
        return BranchInput(task_id=task_id, thread_id=thread_id, tenant_id=tenant_id, trace_id=trace_id,
                           plan_version=plan.plan_version, step_id=step_id, attempt=attempt,
                           intent=plan.intent, entities=dict(plan.entities), deadline=time.time() + AGENT_BUDGET)

    def _done(self, journal: BranchJournal, step_id: str) -> bool:
        return journal.result_for(step_id) is not None

    def _dependents_ok(self, journal: BranchJournal, deps) -> bool:
        for dep in deps:
            res = journal.result_for(dep)
            if res is None or res.status in ('retryable_error', 'fatal_error') or res.status == 'no_result' and res.branch == 'order':
                return False
        return True

    def _fatal(self, inp: BranchInput, agent: str, code: str) -> BranchResult:
        return BranchResult(task_id=inp.task_id, plan_version=inp.plan_version, step_id=inp.step_id,
                            attempt=inp.attempt, branch=agent, status='fatal_error',
                            error=__import__('backend.domain.agent_models', fromlist=['BranchError']).BranchError(code=code, retryable=False, message=code))

    def _compose(self, plan: Plan, results: dict[str, BranchResult]) -> dict[str, Any]:
        evidence: list[dict[str, Any]] = []
        facts: list[str] = []
        for res in results.values():
            evidence.extend(res.evidence)
        if plan.intent in ('order_read', 'logistics_read'):
            for res in (r for r in results.values() if r.branch == 'order' and r.status == 'ok'):
                d = res.data or {}
                facts.append(f"订单 {d.get('order_id')} 当前状态：{_status_text(d.get('order_status'))}，订单金额 {_money(d.get('amount_minor'), d.get('currency'))}。")
            for res in (r for r in results.values() if r.branch == 'logistics' and r.status == 'ok'):
                d = res.data or {}
                line = f"物流信息：{_logistics_text(d.get('status'))}"
                if d.get('last_event'):
                    line += f"，最新轨迹：{d['last_event']}"
                if d.get('eta'):
                    line += f"，预计送达：{d['eta']}"
                facts.append(line + '。')
            no_result = [r for r in results.values() if r.status == 'no_result']
            if no_result:
                facts.append('部分信息暂未查询到记录，暂不能确认，请以平台后续更新为准。')
        elif plan.intent == 'policy_read':
            for res in (r for r in results.values() if r.branch == 'knowledge' and r.status == 'ok'):
                for h in (res.data or {}).get('hits', [])[:1]:
                    facts.append(f"根据《{h.get('doc_id')}》{h.get('version')}：{h.get('snippet')}")
        if not facts:
            return self._handoff({'task_id': '', 'tenant_id': ''}, plan=plan, reason='NO_FACTS',
                                 answer='暂未查询到可确认的信息，已为您转接人工客服进一步核实。')
        return {'status': 'completed', 'resolution': 'answered', 'answer': ' '.join(facts), 'evidence': _dedupe_evidence(evidence)}

    def _handoff(self, task: dict[str, Any], *, plan: Plan | None, reason: str, answer: str) -> dict[str, Any]:
        return {'status': 'handed_off', 'resolution': 'manual_handoff', 'answer': answer, 'evidence': [],
                'handoff_reason': reason}


def _status_text(status: Any) -> str:
    return {'created': '已创建', 'shipped': '已发货', 'delivered': '已送达', 'after_sale': '售后处理中'}.get(str(status), str(status) if status else '未知')


def _logistics_text(status: Any) -> str:
    return {'in_transit': '运输中', 'delivered': '已送达', 'pending': '待揽收', 'signed': '已签收'}.get(str(status), str(status) if status else '待更新')


def _money(amount_minor: Any, currency: Any) -> str:
    if isinstance(amount_minor, int):
        return f"{amount_minor / 100:.2f} {currency or ''}".strip()
    return f"不能确认（{currency or '未知币种'}）"


def _dedupe_evidence(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for item in items:
        key = str(item.get('evidence_id') or (item.get('source'), item.get('order_id'), item.get('as_of')))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out
