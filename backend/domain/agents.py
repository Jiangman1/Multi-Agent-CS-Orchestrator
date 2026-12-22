"""Read-only domain agents (design doc ch.06). Agents only call injected read adapters.

Each agent returns a structured BranchResult for the uniform BranchInput. They never mutate task,
approval, ticket or action tables and never import another agent's implementation.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

from backend.domain.agent_models import AGENT_NAMES, BranchError, BranchInput, BranchResult

# Read port results are three-state (adapters/ports.ts): ok / empty / failed with retryable flag.
class ReadPortError(Exception):
    def __init__(self, code: str, retryable: bool, message: str = '', status: int = 503):
        super().__init__(message or code)
        self.code = code
        self.retryable = retryable
        self.message = message or code
        self.status = status


def _now() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime()) + '%sZ' % ('' if False else '')


def _result(inp: BranchInput, branch: str, status: str, *, data: Any = None,
            evidence: list[dict[str, Any]] | None = None, error: BranchError | None = None,
            observed_at: str | None = None) -> BranchResult:
    return BranchResult(
        task_id=inp.task_id, plan_version=inp.plan_version, step_id=inp.step_id, attempt=inp.attempt,
        branch=branch, status=status, data=data, evidence=list(evidence or []),
        observed_at=observed_at, error=error,
    )


def _fatal(inp: BranchInput, branch: str, code: str, message: str = '') -> BranchResult:
    return _result(inp, branch, 'fatal_error', error=BranchError(code=code, retryable=False, message=message or code))


def _retryable(inp: BranchInput, branch: str, code: str, message: str = '') -> BranchResult:
    return _result(inp, branch, 'retryable_error', error=BranchError(code=code, retryable=True, message=message or code))


class BaseAgent:
    """Shared deadline/exception handling. Subclasses only implement receive()."""
    name: str = ''
    version: str = '1'

    async def run(self, inp: BranchInput) -> BranchResult:
        deadline = inp.deadline
        timeout = None
        if deadline is not None:
            timeout = max(0.0, deadline - time.time())
        try:
            work = self.receive(inp)
            if timeout is not None:
                return await asyncio.wait_for(work, timeout=timeout)
            return await work
        except asyncio.TimeoutError:
            return _retryable(inp, self.name, 'AGENT_TIMEOUT', '分支执行超时')
        except ReadPortError as exc:
            result = _retryable(inp, self.name, exc.code, exc.message) if exc.retryable else _fatal(inp, self.name, exc.code, exc.message)
            return result
        except Exception as exc:  # noqa: BLE001 - isolated agent failure must not crash the graph
            return _retryable(inp, self.name, 'AGENT_INTERNAL', type(exc).__name__)

    async def receive(self, inp: BranchInput) -> BranchResult:  # pragma: no cover - abstract
        raise NotImplementedError


class OrderAgent(BaseAgent):
    name = 'order'
    version = '1'
    schema = {'order_id', 'order_status', 'order_version', 'as_of', 'shipment_ref'}

    def __init__(self, port: Any):
        self.port = port

    async def receive(self, inp: BranchInput) -> BranchResult:
        order_id = inp.entities.get('order_id')
        if not order_id:
            return _fatal(inp, self.name, 'MISSING_ENTITY', '缺少订单编号')
        reply = await self.port.get_order(query={'tenantId': inp.tenant_id, 'orderId': order_id,
                                                   'traceId': inp.trace_id, 'userId': inp.entities.get('user_ref')})
        return self._interpret(inp, reply)

    def _interpret(self, inp: BranchInput, reply: Any) -> BranchResult:
        if not isinstance(reply, dict):
            return _fatal(inp, self.name, 'BAD_PORT_REPLY')
        status = reply.get('status')
        if status == 'failed':
            reason = str(reply.get('reason') or 'DOWNSTREAM_ERROR')
            if reply.get('retryable'):
                return _retryable(inp, self.name, 'ORDER_UNAVAILABLE', reason)
            return _fatal(inp, self.name, 'ORDER_REJECTED', reason)
        if status == 'empty':
            return _result(inp, self.name, 'no_result', observed_at=_iso_now())
        if status != 'ok' or not isinstance(reply.get('data'), dict):
            return _fatal(inp, self.name, 'BAD_PORT_REPLY')
        d = reply['data']
        order_id = inp.entities.get('order_id')
        if d.get('orderId') != order_id:
            return _fatal(inp, self.name, 'ORDER_MISMATCH', '返回订单与请求不一致')
        # Ownership is verified by the adapter/user_ref; status + version must be authoritative fields.
        order_status = d.get('orderStatus') or d.get('status')
        if not order_status or d.get('amountMinor') is None or not d.get('currency'):
            return _fatal(inp, self.name, 'ORDER_INVALID', '订单字段不完整')
        data = {'order_id': d.get('orderId'), 'order_status': order_status,
                'order_version': d.get('orderVersion', 'n/a'), 'as_of': d.get('updatedAt') or _iso_now(),
                'amount_minor': d.get('amountMinor'), 'currency': d.get('currency'),
                'shipment_ref': d.get('shipmentRef')}
        return _result(inp, self.name, 'ok', data=data, observed_at=data['as_of'],
                       evidence=[{'source': '平台-订单', 'order_id': data['order_id'], 'as_of': data['as_of']}])


class LogisticsAgent(BaseAgent):
    name = 'logistics'
    version = '1'

    def __init__(self, port: Any):
        self.port = port

    async def receive(self, inp: BranchInput) -> BranchResult:
        order_id = inp.entities.get('order_id')
        shipment_ref = inp.entities.get('shipment_ref')
        if not order_id and not shipment_ref:
            return _fatal(inp, self.name, 'MISSING_ENTITY', '缺少订单或运单编号')
        reply = await self.port.get_shipment(query={'tenantId': inp.tenant_id, 'orderId': order_id or shipment_ref,
                                                     'traceId': inp.trace_id, 'shipmentRef': shipment_ref})
        return self._interpret(inp, reply)

    def _interpret(self, inp: BranchInput, reply: Any) -> BranchResult:
        if not isinstance(reply, dict):
            return _fatal(inp, self.name, 'BAD_PORT_REPLY')
        status = reply.get('status')
        if status == 'failed':
            reason = str(reply.get('reason') or 'DOWNSTREAM_ERROR')
            if reply.get('retryable'):
                return _retryable(inp, self.name, 'LOGISTICS_UNAVAILABLE', reason)
            return _fatal(inp, self.name, 'LOGISTICS_REJECTED', reason)
        if status == 'empty':
            # No trajectory is a legitimate no_result, never fabricate an ETA.
            return _result(inp, self.name, 'no_result', observed_at=_iso_now())
        if status != 'ok' or not isinstance(reply.get('data'), dict):
            return _fatal(inp, self.name, 'BAD_PORT_REPLY')
        d = reply['data']
        data = {'order_id': d.get('orderId') or inp.entities.get('order_id'),
                'status': d.get('status'), 'last_event': d.get('lastEvent'),
                'eta': d.get('eta'), 'as_of': d.get('updatedAt') or _iso_now()}
        if not data['status']:
            return _fatal(inp, self.name, 'LOGISTICS_INVALID')
        return _result(inp, self.name, 'ok', data=data, observed_at=data['as_of'],
                       evidence=[{'source': '平台-物流', 'order_id': data['order_id'], 'as_of': data['as_of']}])


class KnowledgeAgent(BaseAgent):
    name = 'knowledge'
    version = '1'

    def __init__(self, port: Any):
        self.port = port

    async def receive(self, inp: BranchInput) -> BranchResult:
        query = str(inp.entities.get('message') or inp.intent)
        reply = await self.port.search(query={'tenantId': inp.tenant_id, 'query': query, 'topK': 3,
                                              'traceId': inp.trace_id, 'asOf': inp.entities.get('as_of'),
                                              'department': inp.entities.get('department')})
        return self._interpret(inp, reply)

    def _interpret(self, inp: BranchInput, reply: Any) -> BranchResult:
        if not isinstance(reply, dict):
            return _fatal(inp, self.name, 'BAD_PORT_REPLY')
        status = reply.get('status')
        if status == 'failed':
            reason = str(reply.get('reason') or 'DOWNSTREAM_ERROR')
            if reply.get('retryable'):
                return _retryable(inp, self.name, 'KNOWLEDGE_UNAVAILABLE', reason)
            return _fatal(inp, self.name, 'KNOWLEDGE_REJECTED', reason)
        if status == 'empty':
            return _result(inp, self.name, 'no_result', observed_at=_iso_now())
        if status != 'ok' or not isinstance(reply.get('data'), list):
            return _fatal(inp, self.name, 'BAD_PORT_REPLY')
        hits = [h for h in reply['data'] if isinstance(h, dict) and h.get('docId') and h.get('version') and h.get('snippet')]
        if not hits:
            return _result(inp, self.name, 'no_result', observed_at=_iso_now())
        evidence = [{'evidence_id': f"{h['docId']}@{h['version']}#{h.get('chunkId') or h['docId']}",
                     'doc_version': h['version'], 'chunk_id': h.get('chunkId') or h['docId'],
                     'source': h.get('title') or '平台-政策知识库', 'expires_at': h.get('expiresAt')}
                    for h in hits]
        data = {'summary': hits[0]['snippet'], 'hits': [{'doc_id': h['docId'], 'version': h['version'], 'snippet': h['snippet']} for h in hits]}
        return _result(inp, self.name, 'ok', data=data, evidence=evidence, observed_at=_iso_now())


class RiskAgent(BaseAgent):
    """Deterministic read-only risk policy evaluation. Model proposals can never lower hard gates."""
    name = 'risk'
    version = '1'

    def __init__(self, evaluate: Callable[[dict[str, Any]], dict[str, Any]]):
        self.evaluate = evaluate

    async def receive(self, inp: BranchInput) -> BranchResult:
        context = {'intent': inp.intent, 'action_type': inp.entities.get('action_type'),
                   'amount_minor': inp.entities.get('amount_minor'), 'currency': inp.entities.get('currency'),
                   'policy_version': inp.entities.get('policy_version') or 'risk-rules-v1'}
        try:
            decision = self.evaluate(context)
        except ReadPortError as exc:
            # Rules unavailable => forbid the action and hand off, never silently allow.
            return _result(inp, self.name, 'fatal_error', error=BranchError(code='RISK_RULES_UNAVAILABLE', retryable=False, message=exc.message))
        if not isinstance(decision, dict) or 'needs_approval' not in decision or 'risk_level' not in decision:
            return _fatal(inp, self.name, 'RISK_RULES_INVALID')
        data = {'risk_level': decision['risk_level'], 'needs_approval': bool(decision['needs_approval']),
                'rule_ids': list(decision.get('rule_ids', [])), 'reason': decision.get('reason', ''),
                'rules_version': decision.get('rules_version') or context['policy_version']}
        return _result(inp, self.name, 'ok', data=data, observed_at=_iso_now(),
                       evidence=[{'source': '平台-风控规则', 'rule_version': data['rules_version']}])


def _iso_now() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime()) + 'Z'


class AgentRegistry:
    """Registers agents by name/version and dispatches only registered names. Never crosses agent code."""

    def __init__(self) -> None:
        self._agents: dict[str, BaseAgent] = {}

    def register(self, agent: BaseAgent) -> None:
        if agent.name not in AGENT_NAMES:
            raise ValueError(f'未注册的 Agent：{agent.name}')
        if agent.name in self._agents:
            raise ValueError(f'Agent 重复注册：{agent.name}')
        self._agents[agent.name] = agent

    def names(self) -> tuple[str, ...]:
        return tuple(self._agents)

    async def run(self, agent_name: str, inp: BranchInput) -> BranchResult:
        agent = self._agents.get(agent_name)
        if agent is None:
            return _fatal(inp, agent_name, 'AGENT_NOT_REGISTERED', f'未注册的 Agent：{agent_name}')
        try:
            res = await agent.run(inp)
        except Exception as exc:  # noqa: BLE001
            return _retryable(inp, agent_name, 'AGENT_INTERNAL', type(exc).__name__)
        # A branch must not impersonate another domain or claim a different correlation key.
        if res.branch != agent_name or res.key() != inp.key():
            return _fatal(inp, agent_name, 'BAD_CORRELATION', '分支返回标识不符')
        return res
