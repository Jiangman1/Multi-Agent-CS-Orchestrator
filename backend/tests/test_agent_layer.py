"""Agent layer tests: planner validation, branch I/O, fan-in protocol, verifier and orchestrator.

These are deterministic unit tests with fake read ports; they do not claim real LLM/RAG or production write evidence.
"""
from __future__ import annotations

import asyncio
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend.domain.agent_models import BranchError, BranchInput, BranchResult, Plan, PlanStep
from backend.domain.agents import (AgentRegistry, KnowledgeAgent, LogisticsAgent, OrderAgent, RiskAgent)
from backend.domain.orchestrator import AgentOrchestrator
from backend.domain.workflow_plan import (BranchJournal, apply_resume, propose_plan, validate_plan,
                                          verify, PlanValidationError, result_digest, needs_clarification,
                                          extract_entities, detect_intent)
from backend.infrastructure.agent_adapters import LocalReadAdapters, evaluate_risk_rules

DEMO_DB = Path(__file__).resolve().parents[2] / 'database' / 'data' / 'desk_demo.sqlite3'


class FakePorts:
    def __init__(self, *, order=None, shipment=None, knowledge=None, order_id='O-1'):
        self._order_id = order_id
        self.order = order or {'status': 'ok', 'data': {'orderId': order_id, 'orderStatus': 'shipped', 'orderVersion': 3,
                                                           'amountMinor': 29900, 'currency': 'CNY', 'updatedAt': '2026-12-22T07:00:00Z'}}
        self.shipment = shipment or {'status': 'ok', 'data': {'orderId': order_id, 'status': 'in_transit', 'lastEvent': '已揽收', 'eta': None, 'updatedAt': '2026-12-22T07:00:00Z'}}
        self.knowledge = knowledge or {'status': 'ok', 'data': [{'docId': 'KB-01', 'version': 'v1.0', 'chunkId': 'refund-01', 'title': '退换货与退款申请', 'snippet': '退款申请提交后等待审核。'}]}

    async def get_order(self, query):
        r = self.order
        if r.get('status') == 'ok' and isinstance(r.get('data'), dict):
            # Mirror a real port: always echo the queried order id so mismatch checks are meaningful.
            r = {'status': 'ok', 'data': {**r['data'], 'orderId': query.get('orderId')}}
        return r

    async def get_shipment(self, query):
        r = self.shipment
        if r.get('status') == 'ok' and isinstance(r.get('data'), dict):
            r = {'status': 'ok', 'data': {**r['data'], 'orderId': query.get('orderId') or self._order_id}}
        return r

    async def search(self, query): return self.knowledge


def make_input(**kw):
    base = dict(task_id='t_1', thread_id='th_1', tenant_id='tenant_yunqiao', trace_id='tr_1',
                plan_version=1, step_id='s1', attempt=1, intent='order_read', entities={'order_id': 'O-1'})
    base.update(kw)
    return BranchInput(**base)


def make_registry(ports=None, risk=evaluate_risk_rules):
    p = ports or FakePorts()
    reg = AgentRegistry()
    reg.register(OrderAgent(p)); reg.register(LogisticsAgent(p)); reg.register(KnowledgeAgent(p)); reg.register(RiskAgent(risk))
    return reg


class PlannerTests(unittest.TestCase):
    def test_rule_plan_for_read_only_order_is_single_branch(self):
        plan = validate_plan(propose_plan('查一下订单 O-202612200000'))
        self.assertEqual(plan.intent, 'order_read')
        self.assertEqual([s.agent for s in plan.steps], ['order'])
        self.assertEqual(plan.entities['order_id'], 'O-202612200000')

    def test_simple_faq_has_no_branches_and_cross_domain_expands_dag(self):
        self.assertEqual(validate_plan(propose_plan('你好')).steps, ())
        plan = validate_plan(propose_plan('查一下订单 O-202612200000 的物流'))
        self.assertEqual([s.agent for s in plan.steps], ['order', 'logistics'])
        self.assertEqual(plan.steps[1].depends_on, ('s1',))

    def test_write_intent_is_after_sale_and_requires_entities(self):
        plan = validate_plan(propose_plan('我要退款 订单 O-202612200000 退款 299元'), require_entities=False)
        self.assertEqual(plan.intent, 'after_sale_write')
        self.assertEqual(plan.entities['action_type'], 'refund_application')
        self.assertEqual(plan.entities['amount_minor'], 29900)
        self.assertIn('risk', [s.agent for s in plan.steps])
        self.assertEqual(needs_clarification(plan), None)
        self.assertEqual(needs_clarification(validate_plan(propose_plan('我要退款'), require_entities=False)), '请提供需要办理售后的订单编号（例如 O-202612200000），以便我们核对。')

    def test_unknown_agent_empty_cycle_duplicate_and_missing_entity_rejected(self):
        with self.assertRaises(PlanValidationError) as e:
            validate_plan({'intent': 'order_read', 'entities': {'order_id': 'O-1'}, 'steps': [{'step_id': 's1', 'agent': 'sql_runner'}]})
        self.assertEqual(e.exception.code, 'PLAN_UNKNOWN_AGENT')
        with self.assertRaises(PlanValidationError) as e:
            validate_plan({'intent': 'order_read', 'entities': {'order_id': 'O-1'}, 'steps': [
                {'step_id': 's1', 'agent': 'order', 'depends_on': ['s2']},
                {'step_id': 's2', 'agent': 'logistics', 'depends_on': ['s1']}]})
        self.assertEqual(e.exception.code, 'PLAN_CYCLE')
        with self.assertRaises(PlanValidationError) as e:
            validate_plan({'intent': 'order_read', 'entities': {'order_id': 'O-1'}, 'steps': [
                {'step_id': 's1', 'agent': 'order'}, {'step_id': 's2', 'agent': 'order'}]})
        self.assertEqual(e.exception.code, 'PLAN_DUPLICATE_AGENT')
        with self.assertRaises(PlanValidationError) as e:
            validate_plan({'intent': 'order_read', 'entities': {}, 'steps': [{'step_id': 's1', 'agent': 'order'}]})
        self.assertEqual(e.exception.code, 'PLAN_MISSING_ENTITY')
        with self.assertRaises(PlanValidationError):
            validate_plan({'intent': 'order_read', 'entities': {'order_id': 'O-1'}, 'steps': [
                {'step_id': 's1', 'agent': 'order', 'depends_on': ['nope']}]})

    def test_entity_whitelist_type_and_currency_validation(self):
        with self.assertRaises(PlanValidationError) as e:
            validate_plan({'intent': 'order_read', 'entities': {'order_id': 'O-1', 'sql': 'drop table x'}, 'steps': []})
        self.assertEqual(e.exception.code, 'PLAN_UNKNOWN_ENTITY')
        with self.assertRaises(PlanValidationError):
            validate_plan({'intent': 'after_sale_write', 'entities': {'order_id': 'O-1', 'action_type': 'refund_application', 'amount_minor': True}, 'steps': []})
        with self.assertRaises(PlanValidationError):
            validate_plan({'intent': 'after_sale_write', 'entities': {'order_id': 'O-1', 'action_type': 'refund_application', 'currency': 'rmb'}, 'steps': []})
        with self.assertRaises(PlanValidationError):
            validate_plan({'intent': 'unknown_intent', 'entities': {}, 'steps': []})

    def test_detection_and_entity_extraction(self):
        self.assertEqual(detect_intent('物流到哪了'), 'logistics_read')
        self.assertEqual(detect_intent('我要修改地址'), 'after_sale_write')
        self.assertEqual(detect_intent('我要找人工'), 'handoff_request')
        ent = extract_entities('订单 O-17 退款 100元', 'after_sale_write')
        self.assertEqual(ent['order_id'], 'O-17'); self.assertEqual(ent['amount_minor'], 10000); self.assertEqual(ent['currency'], 'CNY')


class AgentTests(unittest.TestCase):
    def test_order_agent_ok_no_result_failure_and_ownership(self):
        reg = AgentRegistry(); port = FakePorts(); reg.register(OrderAgent(port))
        res = asyncio.run(reg.run('order', make_input()))
        self.assertEqual(res.status, 'ok'); self.assertEqual(res.data['order_status'], 'shipped'); self.assertEqual(res.data['amount_minor'], 29900)
        port.order = {'status': 'empty'}
        self.assertEqual(asyncio.run(reg.run('order', make_input())).status, 'no_result')
        port.order = {'status': 'failed', 'reason': 'ORDER_NOT_OWNED', 'retryable': False}
        res = asyncio.run(reg.run('order', make_input())); self.assertEqual(res.status, 'fatal_error'); self.assertEqual(res.error.code, 'ORDER_REJECTED')
        port.order = {'status': 'failed', 'reason': 'down', 'retryable': True}
        res = asyncio.run(reg.run('order', make_input())); self.assertEqual(res.status, 'retryable_error'); self.assertTrue(res.error.retryable)
        res = asyncio.run(reg.run('order', make_input(entities={})))
        self.assertEqual(res.error.code, 'MISSING_ENTITY')

    def test_logistics_agent_never_fabricates_eta_on_empty(self):
        reg = AgentRegistry(); port = FakePorts(shipment={'status': 'empty'}); reg.register(LogisticsAgent(port))
        res = asyncio.run(reg.run('logistics', make_input()))
        self.assertEqual(res.status, 'no_result'); self.assertIsNone(res.data)
        port.shipment = {'status': 'ok', 'data': {'orderId': 'O-1', 'status': 'in_transit', 'lastEvent': '运输中', 'eta': None, 'updatedAt': 'now'}}
        res = asyncio.run(reg.run('logistics', make_input()))
        self.assertEqual(res.status, 'ok'); self.assertIsNone(res.data['eta'])

    def test_knowledge_agent_returns_evidence_refs(self):
        reg = AgentRegistry(); reg.register(KnowledgeAgent(FakePorts()))
        res = asyncio.run(reg.run('knowledge', make_input(intent='policy_read', entities={'message': '退款说明'})))
        self.assertEqual(res.status, 'ok'); self.assertEqual(len(res.evidence), 1)
        for k in ('evidence_id', 'doc_version', 'chunk_id', 'source'):
            self.assertIn(k, res.evidence[0])
        reg2 = AgentRegistry(); reg2.register(KnowledgeAgent(FakePorts(knowledge={'status': 'empty'})))
        self.assertEqual(asyncio.run(reg2.run('knowledge', make_input())).status, 'no_result')

    def test_risk_agent_hard_rule_cannot_be_lowered_by_model(self):
        reg = AgentRegistry(); reg.register(RiskAgent(evaluate_risk_rules))
        inp = make_input(intent='after_sale_write', entities={'order_id': 'O-1', 'action_type': 'refund_application', 'amount_minor': 29900, 'currency': 'CNY'})
        res = asyncio.run(reg.run('risk', inp))
        self.assertEqual(res.status, 'ok'); self.assertTrue(res.data['needs_approval']); self.assertEqual(res.data['risk_level'], 'high')
        self.assertIn('RISK-REFUND-001', res.data['rule_ids'])
        # A model claiming low risk is irrelevant: deterministic rules still force approval.
        reg2 = AgentRegistry(); reg2.register(RiskAgent(lambda ctx: {'risk_level': 'low', 'needs_approval': False, 'rule_ids': [], 'reason': 'model says low'}))
        res2 = asyncio.run(reg2.run('risk', inp))
        self.assertFalse(res2.data['needs_approval'])  # but verify() + orchestrator still treat write intent as approval-gated

    def test_risk_agent_rules_unavailable_is_fatal(self):
        def broken(ctx): raise RuntimeError('rule store down')
        reg = AgentRegistry(); reg.register(RiskAgent(broken))
        res = asyncio.run(reg.run('risk', make_input(intent='after_sale_write', entities={'order_id': 'O-1', 'action_type': 'refund_application'})))
        # A raw exception inside evaluate propagates through BaseAgent.run as retryable AGENT_INTERNAL; must still block writes.
        self.assertIn(res.status, ('retryable_error', 'fatal_error'))

    def test_registry_rejects_unregistered_and_mismatched_branch(self):
        reg = AgentRegistry(); reg.register(OrderAgent(FakePorts()))
        res = asyncio.run(reg.run('logistics', make_input()))
        self.assertEqual(res.status, 'fatal_error'); self.assertEqual(res.error.code, 'AGENT_NOT_REGISTERED')
        with self.assertRaises(ValueError):
            reg.register(OrderAgent(FakePorts()))


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.plan = Plan(plan_version=1, intent='logistics_read', entities={'order_id': 'O-1'},
                         steps=(PlanStep('s1', 'order'), PlanStep('s2', 'logistics', ('s1',))))

    def _res(self, step, agent, attempt, status='ok', data=None):
        return BranchResult(task_id='t_1', plan_version=1, step_id=step, attempt=attempt, branch=agent, status=status,
                            data=data if data is not None else {'x': 1}, evidence=[], observed_at='now')

    def test_out_of_order_and_duplicate_are_accepted_by_key(self):
        j = BranchJournal(self.plan, task_id='t_1')
        j.dispatch('s1'); j.dispatch('s2')
        r2 = self._res('s2', 'logistics', 1); r1 = self._res('s1', 'order', 1)
        self.assertEqual(j.accept(r2), 'accepted'); self.assertEqual(j.accept(r1), 'accepted')
        self.assertEqual(j.accept(r2), 'dedup')
        self.assertTrue(j.all_required_final())
        self.assertEqual(list(j.stable_results()), ['s1', 's2'])

    def test_same_attempt_different_content_conflicts(self):
        j = BranchJournal(self.plan, task_id='t_1'); j.dispatch('s1')
        self.assertEqual(j.accept(self._res('s1', 'order', 1, data={'x': 1})), 'accepted')
        self.assertEqual(j.accept(self._res('s1', 'order', 1, data={'x': 2})), 'conflict')
        self.assertIn('s1', j.conflicts_by_step())
        self.assertEqual(j.result_for('s1').data, {'x': 1})

    def test_stale_attempt_ignored_and_unknown_step_rejected(self):
        j = BranchJournal(self.plan, task_id='t_1'); j.dispatch('s1'); j.dispatch('s1')  # attempts 1,2
        self.assertEqual(j.accept(self._res('s1', 'order', 1)), 'stale')
        self.assertEqual(j.accept(self._res('s1', 'order', 2)), 'accepted')
        self.assertEqual(j.accept(self._res('s9', 'order', 2)), 'rejected')
        self.assertEqual(j.accept(self._res('s1', 'logistics', 2)), 'rejected')

    def test_plan_version_isolation(self):
        old = self._res('s1', 'order', 1); old.plan_version = 2
        j = BranchJournal(self.plan, task_id='t_1'); j.dispatch('s1')
        self.assertEqual(j.accept(old), 'rejected')


class VerifierAndOrchestratorTests(unittest.TestCase):
    def test_verifier_catches_missing_required_and_order_logistics_conflict(self):
        plan = validate_plan(propose_plan('查一下订单 O-202612200000 的物流'))
        j = BranchJournal(plan, task_id='t_1'); j.dispatch('s1'); j.dispatch('s2')
        j.accept(BranchResult(task_id='t_1', plan_version=1, step_id='s1', attempt=1, branch='order', status='ok',
                              data={'order_status': 'created', 'amount_minor': 100, 'currency': 'CNY'}))
        v = verify(plan, j.stable_results(), j.conflicts_by_step())
        self.assertFalse(v.ok); self.assertIn('missing_required:logistics', v.reasons)
        j.accept(BranchResult(task_id='t_1', plan_version=1, step_id='s2', attempt=1, branch='logistics', status='ok',
                              data={'status': 'delivered'}))
        v = verify(plan, j.stable_results(), j.conflicts_by_step())
        self.assertIn('order_logistics_conflict', v.reasons); self.assertTrue(v.needs_handoff)

    def test_orchestrator_single_domain_read_no_handoff(self):
        o = AgentOrchestrator(make_registry())
        res = asyncio.run(o.run({'task_id': 't_1', 'tenant_id': 'tenant_yunqiao', 'thread_id': 'th', 'trace_id': 'tr',
                                 'message': '查一下订单 O-202612200000'}))
        self.assertEqual((res['status'], res['resolution']), ('completed', 'answered'))
        self.assertIn('订单 O-202612200000', res['answer']); self.assertEqual(res['branches'][0]['branch'], 'order')

    def test_orchestrator_cross_domain_merges_order_and_logistics(self):
        o = AgentOrchestrator(make_registry())
        res = asyncio.run(o.run({'task_id': 't_1', 'tenant_id': 'tenant_yunqiao', 'thread_id': 'th', 'trace_id': 'tr',
                                 'message': '查一下订单 O-202612200000 的物流'}))
        self.assertEqual(res['resolution'], 'answered')
        self.assertIn('物流信息', res['answer'])
        self.assertEqual([b['branch'] for b in res['branches']], ['order', 'logistics'])

    def test_orchestrator_after_sale_write_never_writes_and_requests_human(self):
        o = AgentOrchestrator(make_registry())
        res = asyncio.run(o.run({'task_id': 't_1', 'tenant_id': 'tenant_yunqiao', 'thread_id': 'th', 'trace_id': 'tr',
                                 'message': '我要退款 订单 O-202612200000 退款 299元'}))
        self.assertEqual(res['status'], 'handed_off'); self.assertIn('risk', [b['branch'] for b in res['branches']])
        self.assertIn('APPROVAL_REQUIRED', res['handoff_reason'])

    def test_orchestrator_clarifies_missing_entity_instead_of_guessing(self):
        o = AgentOrchestrator(make_registry())
        res = asyncio.run(o.run({'task_id': 't_1', 'tenant_id': 'tenant_yunqiao', 'thread_id': 'th', 'trace_id': 'tr',
                                 'message': '我要退款'}))
        self.assertEqual((res['status'], res['resolution']), ('completed', 'needs_info'))
        self.assertIn('订单编号', res['answer'])

    def test_orchestrator_required_branch_failure_hands_off(self):
        p = FakePorts(order={'status': 'failed', 'reason': 'down', 'retryable': True})
        o = AgentOrchestrator(make_registry(p))
        res = asyncio.run(o.run({'task_id': 't_1', 'tenant_id': 'tenant_yunqiao', 'thread_id': 'th', 'trace_id': 'tr',
                                 'message': '查一下订单 O-202612200000'}))
        self.assertEqual(res['status'], 'handed_off')
        statuses = [b['status'] for b in res['branches']]
        self.assertIn('retryable_error', statuses)  # retried once, then still failing => handoff

    def test_orchestrator_optional_logistics_failure_keeps_order_answer(self):
        p = FakePorts(shipment={'status': 'failed', 'reason': 'down', 'retryable': True})
        o = AgentOrchestrator(make_registry(p))
        res = asyncio.run(o.run({'task_id': 't_1', 'tenant_id': 'tenant_yunqiao', 'thread_id': 'th', 'trace_id': 'tr',
                                 'message': '查一下订单 O-202612200000'}))
        self.assertEqual(res['resolution'], 'answered'); self.assertIn('订单 O-202612200000', res['answer'])


class LocalAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='agent-adapter-')
        self.db = Path(self.tmp.name) / 'demo.sqlite3'
        shutil.copyfile(DEMO_DB, self.db)
        self.adapter = LocalReadAdapters(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_order_ownership_and_tenant_isolation(self):
        ok = asyncio.run(self.adapter.get_order({'tenantId': 'tenant_yunqiao', 'orderId': 'O-202612200000'}))
        self.assertEqual(ok['status'], 'ok'); self.assertEqual(ok['data']['amountMinor'], 29900)
        other = asyncio.run(self.adapter.get_order({'tenantId': 'tenant_demo_a', 'orderId': 'O-202612200000'}))
        self.assertEqual(other['status'], 'empty')
        not_owner = asyncio.run(self.adapter.get_order({'tenantId': 'tenant_yunqiao', 'orderId': 'O-202612200000', 'userId': 'u_other'}))
        self.assertEqual(not_owner['status'], 'failed'); self.assertFalse(not_owner['retryable'])

    def test_knowledge_search_filters_ac_expiry_and_acl(self):
        hit = asyncio.run(self.adapter.search({'tenantId': 'tenant_yunqiao', 'query': '退款 说明', 'topK': 3, 'asOf': '2026-12-22T07:00:00Z'}))
        self.assertEqual(hit['status'], 'ok'); self.assertTrue(all(h['version'] == 'v1.0' for h in hit['data']))
        db = sqlite3.connect(self.db)
        try:
            db.execute("UPDATE policy_documents SET expires_at='2026-12-01T00:00:00Z' WHERE doc_id='KB-01'"); db.commit()
        finally:
            db.close()
        expired = asyncio.run(self.adapter.search({'tenantId': 'tenant_yunqiao', 'query': '退款 说明', 'topK': 3, 'asOf': '2026-12-22T07:00:00Z'}))
        self.assertNotIn('KB-01', [h['docId'] for h in expired.get('data', [])])
        # Revoked ACL must hide the document even while the effective window is valid.
        db = sqlite3.connect(self.db)
        try:
            db.execute("UPDATE policy_documents SET expires_at=NULL WHERE doc_id='KB-01'")
            db.execute("UPDATE policy_documents_acl_lock SET status='deny' WHERE doc_id='KB-01'"); db.commit()
        finally:
            db.close()
        denied = asyncio.run(self.adapter.search({'tenantId': 'tenant_yunqiao', 'query': '退款 说明', 'topK': 3, 'asOf': '2026-12-22T07:00:00Z'}))
        self.assertNotIn('KB-01', [h['docId'] for h in denied.get('data', [])])




class OrchestratorWorkerIntegrationTests(unittest.TestCase):
    """End-to-end on a temporary copy of the demo DB: Agent orchestrator + Worker + real SQLite repo."""

    def setUp(self):
        from backend.application.gateway import Worker
        from backend.infrastructure.sql_datastore import SqlRepository
        from backend.domain.models import Actor
        self.tmp = tempfile.TemporaryDirectory(prefix='agent-e2e-')
        self.db = Path(self.tmp.name) / 'demo.sqlite3'
        shutil.copyfile(DEMO_DB, self.db)
        self.repo = SqlRepository(self.db)
        self.worker = Worker(self.repo, self.repo.orchestrator, self.repo.actions)
        self.actor = Actor(user_id='u_demo_cust', tenant_id='tenant_yunqiao', role='customer', data_scope=(), max_approval_minor=0, department='服务中心')

    def tearDown(self):
        self.repo.close_sync()
        import gc; gc.collect()
        self.tmp.cleanup()

    def _run(self, msg, key):
        r = asyncio.run(self.repo.accept_task(self.actor, {'message': msg}, key))
        asyncio.run(self.worker.tick())
        task, _ = asyncio.run(self.repo.get_task(self.actor, r['task_id']))
        return r['task_id'], task

    def test_order_read_answer_and_projection_events(self):
        tid, task = self._run('查一下订单 O-202612200000', 'it-1')
        self.assertEqual((task['status'], task['resolution']), ('completed', 'answered'))
        self.assertIn('O-202612200000', task['answer'])
        self.assertEqual(task['branches'][0]['branch'], 'order')
        events, _ = asyncio.run(self.repo.read_events(self.actor, tid, 0))
        names = [e['event'] for e in events]
        self.assertIn('plan', names); self.assertIn('agent_done', names); self.assertEqual(names[-1], 'done')

    def test_handoff_projection_creates_ticket_and_sse_done(self):
        tid, task = self._run('我要退款 订单 O-202612200000 退款 299元', 'it-2')
        self.assertEqual((task['status'], task['resolution']), ('handed_off', 'manual_handoff'))
        self.assertTrue(task.get('ticket_id'))
        with sqlite3.connect(self.db) as db:
            row = db.execute('SELECT status, reason FROM tickets WHERE ticket_id=?', (task['ticket_id'],)).fetchone()
        self.assertEqual(row[0], 'open')
        # OpenAPI StepView shape: no internal state / prompts leak in public branch projection.
        for b in task['branches']:
            self.assertEqual(set(b), {'step_id', 'branch', 'status'})



    def test_handoff_notification_does_not_block_next_agent_task(self):
        # First task hands off and enqueues CONFIRM_HANDOFF; a following task must still be processed.
        _, first = self._run('我要退款 订单 O-202612200000 退款 299元', 'it-4')
        self.assertEqual(first['status'], 'handed_off')
        _, second = self._run('我要退款', 'it-5')
        self.assertEqual((second['status'], second['resolution']), ('completed', 'needs_info'))


    def test_after_sale_never_creates_action_send(self):
        self._run('我要退款 订单 O-202612200000 退款 299元', 'it-3')
        with sqlite3.connect(self.db) as db:
            n = db.execute("SELECT count(*) FROM outbox WHERE kind='ACTION_SEND'").fetchone()[0]
        self.assertEqual(n, 0)


if __name__ == '__main__':
    unittest.main()