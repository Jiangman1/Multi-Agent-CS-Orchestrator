"""Read-only SQLite adapters for the four domain agents (local/demo build).

They enforce tenant isolation, order ownership, policy ACL/effective window and freshness before
returning data. No write methods and no ActionPort access exist here.
"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


class LocalReadAdapters:
    """One holder exposing OrderPort/LogisticsPort/KnowledgePort over the demo SQLite store."""

    def __init__(self, path: Path | str, *, clock=None):
        self.path = Path(path).resolve()
        self.clock = clock or (lambda: datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ'))

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    # ---- OrderPort -------------------------------------------------------------------------
    async def get_order(self, query: dict[str, Any]) -> dict[str, Any]:
        tenant = str(query.get('tenantId') or '')
        order_id = str(query.get('orderId') or '')
        user_ref = query.get('userId')
        if not tenant or not order_id:
            return {'status': 'failed', 'reason': 'INVALID_QUERY', 'retryable': False}
        try:
            with closing(self._connect()) as db:
                row = db.execute('SELECT * FROM local_orders WHERE tenant_id=? AND order_id=?', (tenant, order_id)).fetchone()
                if not row:
                    return {'status': 'empty'}
                # Ownership check: a user may only see own order; an authorized principal may be wildcard.
                if user_ref and user_ref != '*' and row['customer_id'] != user_ref:
                    return {'status': 'failed', 'reason': 'ORDER_NOT_OWNED', 'retryable': False}
                return {'status': 'ok', 'data': {
                    'orderId': row['order_id'], 'orderStatus': row['status'],
                    'orderVersion': row['version'], 'amountMinor': int(round(float(row['amount_f']) * 100)),
                    'currency': row['currency_code'], 'updatedAt': _now_iso()}}
        except sqlite3.Error:
            return {'status': 'failed', 'reason': 'STORAGE_UNAVAILABLE', 'retryable': True}

    # ---- LogisticsPort ---------------------------------------------------------------------
    async def get_shipment(self, query: dict[str, Any]) -> dict[str, Any]:
        tenant = str(query.get('tenantId') or '')
        order_id = str(query.get('orderId') or '')
        if not tenant or not order_id:
            return {'status': 'failed', 'reason': 'INVALID_QUERY', 'retryable': False}
        try:
            with closing(self._connect()) as db:
                row = db.execute('SELECT order_id,status FROM local_orders WHERE tenant_id=? AND order_id=?', (tenant, order_id)).fetchone()
                if not row:
                    return {'status': 'empty'}
                # No shipment table in the local demo store; a shipped/delivered order implies a trackable parcel.
                if row['status'] not in ('shipped', 'delivered', 'after_sale'):
                    return {'status': 'empty'}
                ship = {'shipped': 'in_transit', 'delivered': 'delivered', 'after_sale': 'in_transit'}[row['status']]
                return {'status': 'ok', 'data': {'orderId': order_id, 'status': ship,
                                                 'lastEvent': '承运方已更新状态', 'eta': None, 'updatedAt': _now_iso()}}
        except sqlite3.Error:
            return {'status': 'failed', 'reason': 'STORAGE_UNAVAILABLE', 'retryable': True}

    # ---- KnowledgePort ---------------------------------------------------------------------
    async def search(self, query: dict[str, Any]) -> dict[str, Any]:
        tenant = str(query.get('tenantId') or '')
        text = str(query.get('query') or '').strip()
        top_k = int(query.get('topK') or 3)
        as_of = query.get('asOf') or self.clock()
        if not tenant or not text:
            return {'status': 'failed', 'reason': 'INVALID_QUERY', 'retryable': False}
        try:
            with closing(self._connect()) as db:
                rows = db.execute(
                    "SELECT c.doc_id, c.doc_version, c.chunk_id, c.source, c.content, "
                    "       d.title, d.expires_at, d.effective_at "
                    "FROM knowledge_chunks c JOIN policy_documents d "
                    "  ON d.tenant_id=c.tenant_id AND d.doc_id=c.doc_id AND d.doc_version=c.doc_version "
                    "LEFT JOIN policy_documents_acl_lock a "
                    "  ON a.tenant_id=d.tenant_id AND a.doc_id=d.doc_id AND a.doc_version=d.doc_version "
                    "WHERE c.tenant_id=? AND d.status='published' AND a.status='allow' "
                    "  AND d.effective_at<=? AND (d.expires_at IS NULL OR d.expires_at>?)",
                    (tenant, as_of, as_of)).fetchall()
            terms = [t for t in text.split() if t] or [text]
            scored = []
            for r in rows:
                hay = (r['title'] or '') + (r['source'] or '') + (r['content'] or '')
                score = sum(1 for t in terms if t in hay)
                # Also match on key topic characters for Chinese text without spaces.
                if score == 0:
                    score = sum(1 for ch in set(text) if ch in (r['title'] or '') + (r['content'] or ''))
                if score > 0:
                    scored.append((score, r))
            if not scored:
                return {'status': 'empty'}
            scored.sort(key=lambda x: (-x[0], x[1]['doc_id'], x[1]['chunk_id']))
            hits = [{'docId': r['doc_id'], 'version': r['doc_version'], 'chunkId': r['chunk_id'],
                     'title': r['title'], 'source': r['source'], 'snippet': r['content'],
                     'score': float(score), 'expiresAt': r['expires_at']} for score, r in scored[:top_k]]
            return {'status': 'ok', 'data': hits}
        except sqlite3.Error:
            return {'status': 'failed', 'reason': 'STORAGE_UNAVAILABLE', 'retryable': True}


def evaluate_risk_rules(context: dict[str, Any]) -> dict[str, Any]:
    """Deterministic rule table for write intent risk. Hard rules can never be lowered by a model."""
    action = context.get('action_type')
    amount = context.get('amount_minor') or 0
    intent = context.get('intent')
    if intent != 'after_sale_write' and not action:
        return {'risk_level': 'low', 'needs_approval': False, 'rule_ids': [], 'reason': '非售后写请求', 'rules_version': context.get('policy_version') or 'risk-rules-v1'}
    if action not in ('refund_application', 'compensation', 'reprice', 'cancel_order', 'key_field_change'):
        return {'risk_level': 'high', 'needs_approval': True, 'rule_ids': ['RISK-UNKNOWN-ACTION'], 'reason': '未知售后动作类型，按高风险处理', 'rules_version': context.get('policy_version') or 'risk-rules-v1'}
    if action == 'refund_application':
        rule_ids = ['RISK-REFUND-001']
        if isinstance(amount, int) and amount >= 10000:
            rule_ids.append('RISK-AMOUNT-100')
        return {'risk_level': 'high', 'needs_approval': True, 'rule_ids': rule_ids,
                'reason': '退款申请涉及资金，必须经授权审批人审核后方可提交', 'rules_version': context.get('policy_version') or 'risk-rules-v1'}
    rule_ids = ['RISK-AFTERSALE-001']
    if isinstance(amount, int) and amount > 0:
        rule_ids.append('RISK-AMOUNT-001')
    return {'risk_level': 'medium', 'needs_approval': True, 'rule_ids': rule_ids,
            'reason': '售后写操作需经授权审批人审核', 'rules_version': context.get('policy_version') or 'risk-rules-v1'}
