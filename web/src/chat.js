'use strict';
/* 云桥客户聊天页逻辑。无构建依赖；离线示例模式与真实后端模式共用同一渲染层。 */
(function () {
  const CFG_KEY = 'yunqiao.chat.conn.v1';
  const ORDERS = {
    'O-202612200000': { status: '已创建', amount: '299.00 CNY', shipped: false },
    'O-202612200001': { status: '已发货', amount: '599.00 CNY', shipped: true },
  };
  const BRANCH_LABEL = { order: '订单', logistics: '物流', knowledge: '知识', risk: '风控' };
  const STATUS_LABEL = { ok: '完成', no_result: '无结果', retryable_error: '可重试失败', fatal_error: '失败', partial: '部分' };

  const els = {};
  let state = { mode: 'offline', base: '', token: '', sending: false, lastTaskId: null };

  function $(id) { return document.getElementById(id); }

  function loadCfg() {
    try {
      const raw = JSON.parse(localStorage.getItem(CFG_KEY) || '{}');
      if (typeof raw.base === 'string') state.base = raw.base;
      if (typeof raw.token === 'string') state.token = raw.token;
    } catch (_) { /* ignore corrupt storage */ }
  }
  function saveCfg() {
    try { localStorage.setItem(CFG_KEY, JSON.stringify({ base: state.base, token: state.token })); } catch (_) { /* ignore */ }
  }

  function setConn(text, cls) {
    els.connState.textContent = text;
    els.connState.className = 'conn' + (cls ? ' ' + cls : '');
  }

  function toast(text) {
    els.toast.textContent = text;
    els.toast.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => els.toast.classList.remove('show'), 2600);
  }

  // ---------- 渲染 ----------
  function addMessage(role, text, meta) {
    const wrap = document.createElement('div');
    wrap.className = 'msg ' + (role === 'user' ? 'user' : 'bot');
    const bubble = document.createElement('div');
    bubble.className = 'bubble' + (meta && meta.error ? ' error' : '');
    bubble.textContent = text; // textContent: never inject HTML from agent output
    wrap.appendChild(bubble);
    if (meta && meta.tags && meta.tags.length) {
      const row = document.createElement('div');
      row.className = 'meta';
      for (const t of meta.tags) {
        const s = document.createElement('span');
        s.className = 'tag' + (t.kind ? ' ' + t.kind : '');
        s.textContent = t.text;
        row.appendChild(s);
      }
      wrap.appendChild(row);
    }
    els.messages.appendChild(wrap);
    els.messages.scrollTop = els.messages.scrollHeight;
    return bubble;
  }

  function setProgress(visible, text, branches) {
    els.progress.hidden = !visible;
    if (text) els.progressText.textContent = text;
    els.progressBranches.innerHTML = '';
    if (branches && branches.length) {
      for (const b of branches) {
        const chip = document.createElement('span');
        const failed = b.status === 'retryable_error' || b.status === 'fatal_error';
        chip.className = 'branch-chip' + (b.status === 'ok' ? ' ok' : failed ? ' failed' : '');
        chip.textContent = (BRANCH_LABEL[b.branch] || b.branch) + '·' + (STATUS_LABEL[b.status] || b.status || '');
        els.progressBranches.appendChild(chip);
      }
    }
  }

  function tagsFromResult(task) {
    const tags = [];
    if (task.resolution === 'needs_info') tags.push({ text: '需要补充信息', kind: 'warn' });
    if (task.resolution === 'answered') tags.push({ text: '已核实回答' });
    if (task.status === 'handed_off' || task.resolution === 'manual_handoff') tags.push({ text: '已转人工', kind: 'info' });
    if (task.ticket_id) tags.push({ text: '工单 ' + task.ticket_id });
    if (Array.isArray(task.evidence)) {
      const seen = new Set();
      for (const e of task.evidence.slice(0, 3)) {
        const label = e.source || e.doc_version || e.evidence_id || '证据';
        if (!seen.has(label)) { seen.add(label); tags.push({ text: '来源：' + label }); }
      }
    }
    return tags;
  }

  // ---------- 离线示例模式（无后端也能体验完整对话） ----------
  function offlineReply(text) {
    const t = text.trim();
    if (!t) return { text: '请输入您的问题。' };
    if (/转人工|人工客服|找人工/.test(t)) {
      return { text: '已为您转接人工客服，请稍候。', tags: [{ text: '已转人工', kind: 'info' }, { text: '工单 TK-DEMO-001' }], handoff: true };
    }
    const orderMatch = t.match(/\b(O-\d{2,16})\b/);
    const orderId = orderMatch ? orderMatch[1] : null;
    if (/退款|退货|补偿|改价|取消订单|修改地址/.test(t)) {
      if (!orderId) return { text: '请提供需要办理售后的订单编号（例如 O-202612200000），以便我们核对。', tags: [{ text: '需要补充信息', kind: 'warn' }] };
      return {
        text: '您的售后申请需经人工审核后处理，是否受理及结果以审核与业务回执为准。',
        tags: [{ text: '已转人工', kind: 'info' }, { text: '工单 TK-DEMO-002' }, { text: '来源：平台-风控规则' }],
        handoff: true,
      };
    }
    if (/物流|快递|运单|发货|到货|配送|配送|派送/.test(t)) {
      if (!orderId) return { text: '请提供订单编号（例如 O-202612200000），或运单号，以便查询。', tags: [{ text: '需要补充信息', kind: 'warn' }] };
      const o = ORDERS[orderId];
      if (!o) return { text: '暂未查询到该订单的可用记录，已为您转接人工客服进一步核实。', tags: [{ text: '已转人工', kind: 'info' }], handoff: true };
      const logistics = o.shipped ? '物流信息：运输中，最新轨迹：承运方已更新状态。' : '部分信息暂未查询到记录，暂不能确认，请以平台后续更新为准。';
      return {
        text: `订单 ${orderId} 当前状态：${o.status}，订单金额 ${o.amount}。 ${logistics}`,
        tags: [{ text: '已核实回答' }, { text: '来源：平台-订单' }, { text: '来源：平台-物流' }],
      };
    }
    if (orderId) {
      const o = ORDERS[orderId];
      if (!o) return { text: '暂未查询到该订单的可用记录，已为您转接人工客服进一步核实。', tags: [{ text: '已转人工', kind: 'info' }], handoff: true };
      return { text: `订单 ${orderId} 当前状态：${o.status}，订单金额 ${o.amount}。`, tags: [{ text: '已核实回答' }, { text: '来源：平台-订单' }] };
    }
    if (/保修|政策|规则|发票|流程|多久/.test(t)) {
      return { text: '暂未检索到可确认的说明，已为您转接人工客服进一步核实。', tags: [{ text: '已转人工', kind: 'info' }], handoff: true };
    }
    if (/^(你好|您好|hi|hello)/i.test(t)) {
      return { text: '您好，这里是云桥电商智能客服。请告诉我需要查询的订单（例如 O-202612200000）、物流或售后问题。', tags: [{ text: '已核实回答' }] };
    }
    return { text: '暂未查询到可确认的信息，已为您转接人工客服进一步核实。', tags: [{ text: '已转人工', kind: 'info' }], handoff: true };
  }

  // ---------- 后端模式 ----------
  function newKey() {
    if (window.crypto && crypto.randomUUID) return 'chat-' + crypto.randomUUID();
    return 'chat-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
  }

  function authHeaders(extra) {
    return Object.assign({ Authorization: 'Bearer ' + state.token }, extra || {});
  }

  async function connectCheck() {
    try {
      const res = await fetch(state.base.replace(/\/$/, '') + '/health', { headers: { Accept: 'application/json' } });
      if (!res.ok) return { ok: false, message: '健康检查未通过（HTTP ' + res.status + '）' };
      const j = await res.json();
      return { ok: true, status: j.status };
    } catch (e) {
      return { ok: false, message: '无法连接后端，请确认服务已启动（' + (state.base || '未填地址') + '）' };
    }
  }

  async function sendViaBackend(text) {
    const base = state.base.replace(/\/$/, '');
    setProgress(true, '已发送，等待受理…', []);
    const key = newKey();
    let res;
    try {
      res = await fetch(base + '/api/chat', {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json', 'Idempotency-Key': key, Accept: 'application/json' }),
        body: JSON.stringify({ message: text }),
      });
    } catch (e) {
      setProgress(false);
      addMessage('bot', '网络异常，消息未确认，请稍后重试。', { error: true });
      return;
    }
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      setProgress(false);
      const msg = body.code === 'UNAUTHENTICATED' ? '登录令牌无效或已过期，请在“连接设置”更新令牌。'
        : body.message ? '请求未被受理：' + body.message : '请求失败（HTTP ' + res.status + '）';
      addMessage('bot', msg, { error: true });
      return;
    }
    state.lastTaskId = body.task_id;
    setProgress(true, 'AI 客服处理中…', []);
    await pollTask(base, body.task_id, 0);
  }

  async function pollTask(base, taskId, cursor) {
    const deadline = Date.now() + 20000;
    while (Date.now() < deadline) {
      let res;
      try {
        res = await fetch(base + '/api/tasks/' + encodeURIComponent(taskId), { headers: authHeaders({ Accept: 'application/json' }) });
      } catch (_) { break; }
      if (res.status === 404) { setProgress(false); addMessage('bot', '任务不存在或无权查看。', { error: true }); return; }
      if (!res.ok) { break; }
      const task = await res.json();
      if (Array.isArray(task.branches) && task.branches.length) {
        setProgress(true, 'AI 客服处理中…', task.branches);
      }
      if (['completed', 'handed_off', 'failed'].includes(task.status)) {
        return finishTask(task);
      }
      // Try SSE once for intermediate events/progress (optional, falls back to polling).
      await sleep(180);
    }
    setProgress(false);
    addMessage('bot', '处理时间较长，请稍后在任务页刷新查看，或点击“新对话”重试。', { tags: [{ text: '待确认', kind: 'warn' }] });
  }

  function finishTask(task) {
    setProgress(false);
    if (task.status === 'failed') {
      addMessage('bot', '抱歉，我暂时无法完成该请求，请稍后重试或转人工。', { error: true, tags: [{ text: '失败', kind: 'warn' }] });
      return;
    }
    const text = task.answer || (task.status === 'handed_off' ? '已为您转接人工客服，请稍候。' : '处理完成。');
    const isHandoff = task.status === 'handed_off' || task.resolution === 'manual_handoff';
    addMessage('bot', text, { tags: tagsFromResult(task) });
    if (isHandoff) {
      const body = task.ticket_id
        ? '您的请求已转接人工客服。\n工单编号：' + task.ticket_id + '\n请留意客服后续联系；是否受理及结果以人工核实为准。'
        : '您的请求已转接人工客服，请稍候。';
      showTicket(task.ticket_id, body);
    }
  }

  function showTicket(ticketId, body) {
    if (els.ticketDialog && els.ticketDialog.showModal) {
      els.ticketBody.textContent = body;
      try { els.ticketDialog.showModal(); } catch (_) { /* ignore */
        toast('已转人工' + (ticketId ? '，工单 ' + ticketId : ''));
      }
    } else {
      toast('已转人工' + (ticketId ? '，工单 ' + ticketId : ''));
    }
  }

  function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

  // ---------- 发送入口 ----------
  async function send() {
    if (state.sending) return;
    const text = els.messageInput.value.trim();
    if (!text) return;
    state.sending = true;
    els.btnSend.disabled = true;
    els.messageInput.value = '';
    autoGrow();
    addMessage('user', text);
    try {
      if (state.mode === 'backend') {
        await sendViaBackend(text);
      } else {
        await sleep(260);
        const r = offlineReply(text);
        addMessage('bot', r.text, { tags: r.tags });
        if (r.handoff) showTicket('TK-DEMO-001', '您的请求已转接人工客服（离线示例模式）。\n真实环境中这里会显示后端生成的工单编号。');
      }
    } finally {
      state.sending = false;
      els.btnSend.disabled = false;
      els.messageInput.focus();
    }
  }

  function autoGrow() {
    els.messageInput.style.height = 'auto';
    els.messageInput.style.height = Math.min(132, els.messageInput.scrollHeight) + 'px';
  }

  function reset() {
    els.messages.innerHTML = '';
    state.lastTaskId = null;
    setProgress(false);
    addMessage('bot', '您好！我是云桥电商智能客服。可以帮您查询订单、物流，解答退换货流程，或为您转接人工客服。', { tags: [{ text: state.mode === 'backend' ? '已连接后端' : '离线示例' }] });
  }

  function applyConnectionUI() {
    els.apiBase.value = state.base;
    els.apiToken.value = state.token;
    if (state.mode === 'backend') setConn('已连接后端：' + state.base, 'online');
    else setConn('离线示例模式（未连接后端）', 'offline');
  }

  async function useBackend() {
    const base = els.apiBase.value.trim().replace(/\/$/, '');
    const token = els.apiToken.value.trim();
    els.connHint.className = 'hint';
    els.connHint.textContent = '';
    if (!base || !/^https?:\/\//.test(base)) { els.connHint.className = 'hint err'; els.connHint.textContent = '请填写完整后端地址，如 http://127.0.0.1:8088'; return; }
    if (!token) { els.connHint.className = 'hint err'; els.connHint.textContent = '请填写本地联调令牌'; return; }
    state.base = base; state.token = token;
    setConn('正在连接后端…', '');
    const probe = await connectCheck();
    if (!probe.ok) {
      els.connHint.className = 'hint err';
      els.connHint.textContent = probe.message;
      setConn('离线示例模式（连接失败）', 'offline');
      return;
    }
    // Probe auth with a harmless read: approvals requires agent/supervisor, health doesn't need auth.
    // Use a task read that we know is harmless; simply trust the token now and validate on first send.
    state.mode = 'backend';
    saveCfg();
    els.connHint.textContent = '已连接后端（健康检查 ' + probe.status + '）';
    els.settingsPanel.hidden = true;
    els.btnSettings.setAttribute('aria-expanded', 'false');
    applyConnectionUI();
    reset();
    toast('已连接后端');
  }

  function useOffline() {
    state.mode = 'offline';
    els.connHint.textContent = '已切回离线示例模式';
    els.settingsPanel.hidden = true;
    els.btnSettings.setAttribute('aria-expanded', 'false');
    applyConnectionUI();
    reset();
  }

  function boot() {
    for (const id of ['messages', 'progress', 'progressText', 'progressBranches', 'chatForm', 'messageInput', 'btnSend', 'connState', 'btnSettings', 'btnReset', 'settingsPanel', 'apiBase', 'apiToken', 'btnConnect', 'btnDisconnect', 'connHint', 'ticketDialog', 'ticketBody', 'toast']) {
      els[id] = $(id);
    }
    if (!els.messages) return;
    loadCfg();
    state.mode = state.base && state.token ? 'backend' : 'offline';
    applyConnectionUI();
    reset();

    els.btnSettings.addEventListener('click', () => {
      const open = els.settingsPanel.hidden;
      els.settingsPanel.hidden = !open;
      els.btnSettings.setAttribute('aria-expanded', String(open));
    });
    els.btnReset.addEventListener('click', () => { reset(); toast('已开始新对话'); });
    els.btnConnect.addEventListener('click', useBackend);
    els.btnDisconnect.addEventListener('click', useOffline);
    els.chatForm.addEventListener('submit', (ev) => { ev.preventDefault(); send(); });
    els.messageInput.addEventListener('input', autoGrow);
    els.messageInput.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); send(); }
    });
    // Quick suggestion chips for testing.
    addSuggestions();
  }

  function addSuggestions() {
    const wrap = document.createElement('div');
    wrap.className = 'meta';
    wrap.style.margin = '0 0 4px 4px';
    const tips = ['查一下订单 O-202612200000 的物流', '我要退款 订单 O-202612200000 退款 299元', '我要退款', '转人工'];
    for (const t of tips) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'branch-chip';
      b.style.cursor = 'pointer';
      b.textContent = t;
      b.addEventListener('click', () => { els.messageInput.value = t; autoGrow(); els.messageInput.focus(); });
      wrap.appendChild(b);
    }
    els.progress.parentElement.insertBefore(wrap, els.progress);
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
    else boot();
  }
  // Expose for tests.
  if (typeof window !== 'undefined') {
    window.ChatPage = { offlineReply, state, reset };
  }
})();
