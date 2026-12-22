'use strict';
function closeModal() {
  if ($('modal').open) $('modal').close();
}
function enter(i) {
  idx = i;
  page = 0;
  room = true;
  side = 0;
  detail = false;
  chat().unread = 0;
  save();
  draw();
}
function copy(value) {
  function fallback() {
    dialog(
      '复制内容',
      `<input class="input" readonly id="copyValue" value="${esc(value)}"><p class="sub">请按 Ctrl + C 复制。</p>`,
    );
    $('copyValue').select();
  }
  if (navigator.clipboard)
    navigator.clipboard
      .writeText(value)
      .then(() => toast('已复制'))
      .catch(fallback);
  else fallback();
}
function fillDraft(text) {
  const c = chat();
  if (!['ai', 'human'].includes(c.mode)) {
    toast('仅接待中的会话可以编辑草稿');
    return;
  }
  c.draft = [c.draft, text].filter(Boolean).join('\n').slice(0, 4000);
  save();
  if (page !== 0) enter(idx);
  $('draft').value = c.draft;
  $('draft').focus();
  $('draft').scrollTop = $('draft').scrollHeight;
}
function handle(action) {
  const [kind, v, w] = action.split(':'),
    c = chat(),
    n = Number(v),
    m = $('modal');
  if (kind !== 'record' && kind !== 'saveNote') closeModal();
  switch (kind) {
    case 'close':
      break;
    case 'page':
      page = n;
      tableFilter = 'all';
      search = '';
      detail = false;
      room = false;
      draw();
      break;
    case 'back':
      room = false;
      detail = false;
      draw();
      break;
    case 'select':
      enter(n);
      break;
    case 'side':
      side = n;
      info();
      break;
    case 'detail':
      detail = !detail;
      $('app').classList.toggle('details', detail);
      break;
    case 'filter':
      if (v) {
        filter = v;
        list();
      } else
        dialog(
          '筛选会话',
          Object.entries({
            all: '全部会话',
            unread: '仅未读',
            ai: 'AI 接待',
            wait: '等待接管',
            human: '人工接待',
            closed: '已结束',
          })
            .map(([x, y]) =>
              btn('filter:' + x, y + (filter === x ? '  ✓' : ''), filter === x ? 'quiet' : 'btn'),
            )
            .join(''),
        );
      break;
    case 'state':
      tableFilter = v;
      drawPage();
      break;
    case 'online':
      dialog(
        '接待状态',
        btn('presence:on', '在线接待 · 可以接管新会话', data.online ? 'quiet' : 'btn') +
          btn('presence:off', '忙碌 · 暂停接管新会话', !data.online ? 'quiet' : 'btn'),
      );
      break;
    case 'presence':
      data.online = v === 'on';
      save();
      draw();
      break;
    case 'alerts':
      dialog(
        '消息中心',
        btn('page:1', `待接管工单　${data.chats.filter((c) => c.mode === 'wait').length}`) +
          btn('page:2', `待处理审批　${pending()}`) +
          '<p class="sub">仅显示当前演示队列中的待办事项。</p>',
      );
      break;
    case 'more':
      dialog(
        '会话操作',
        btn('note', '添加内部备注') +
          btn('copy:id', '复制会话编号') +
          btn('showTrace', '查看 Agent 轨迹') +
          (c.ticket ? btn('ticket:' + idx, '查看关联工单') : '') +
          btn('order', '查看关联订单'),
      );
      break;
    case 'showTrace':
      side = 1;
      info();
      if (matchMedia('(max-width:1120px)').matches) {
        detail = true;
        $('app').classList.add('details');
      }
      break;
    case 'handoff':
    case 'claim':
    case 'finish': {
      const stage = kind === 'finish' ? 'end' : kind;
      if (transition(c, stage)) {
        list();
        drawChat();
        info();
        toast(
          {
            handoff: `已转人工 · 工单 ${c.ticket}，等待接管`,
            claim: '已接管，后续消息由您回复',
            end: '已结束会话',
          }[stage],
        );
      }
      break;
    }
    case 'end':
      dialog(
        '结束会话',
        `<p>确认结束与 ${c.name} 的会话并将工单标记为已解决？</p><div class="row">${btn('close', '取消')}${btn('finish', '确认结束', 'primary')}</div>`,
      );
      break;
    case 'send': {
      if (!c.draft.trim()) {
        toast('请先输入回复内容');
        $('draft')?.focus();
        break;
      }
      if (c.mode === 'ai') {
        if (!data.online) throw Error('请切换至在线接待再接管。');
        transition(c, 'handoff');
        transition(c, 'claim');
      }
      if (send(c, c.draft)) {
        drawChat();
        info();
        list();
        toast('已添加到演示会话');
        $('draft').focus();
      } else toast('当前状态不能发送');
      break;
    }
    case 'refresh':
      tipStyle = 1 - tipStyle;
      $('tip').textContent = tipStyle
        ? '您好，已收到您的' + c.type + '问题。如需进一步核实，我可以为您转接人工客服。'
        : c.tip;
      break;
    case 'apply':
      fillDraft($('tip').textContent);
      break;
    case 'phrases':
      dialog('快捷回复', phrases.map((x, i) => btn('insert:' + i, x, 'phrase')).join(''));
      break;
    case 'insert':
      fillDraft(phrases[n]);
      break;
    case 'policies':
      dialog(
        '引用知识话术',
        policy.map(([type, title], i) => btn('use:' + i, `${type} · ${title}`, 'phrase')).join(''),
      );
      break;
    case 'use':
      fillDraft(policy[n][3]);
      break;
    case 'pick':
      fillDraft('商品：AirWave Pro 无线降噪耳机（石墨灰 / 标准版）');
      break;
    case 'ticket': {
      const r = data.chats[n];
      dialog(
        '工单 ' + r.ticket,
        item('会话客户', r.name) +
          item('类型', r.type) +
          item('接待状态', status(r)) +
          item('接待坐席', r.mode === 'wait' ? '等待领取' : '陈知夏') +
          item('关联订单', r.no) +
          `<p class="sub">最近客户消息</p><p>${esc(r.messages.filter((m) => m.from === 'user').at(-1).text)}</p>` +
          btn('select:' + n, '进入会话', 'primary'),
      );
      break;
    }
    case 'order':
      dialog(
        '订单详情',
        item('订单编号', c.no) +
          item('商品', 'AirWave Pro 无线降噪耳机') +
          item('规格', '石墨灰 / 标准版 × 1') +
          item('订单状态', tag(c.order)) +
          item('实付金额', c.order === '待付款' ? '未支付' : '¥899.00') +
          shipping(c, true),
      );
      break;
    case 'shipping':
      dialog('全部物流轨迹', shipping(c, true));
      break;
    case 'copy':
      copy(v === 'shipping' ? 'SF14382960175' : c[v]);
      break;
    case 'color':
      copy('var(--' + v + ')');
      break;
    case 'note':
      dialog(
        '内部备注',
        `<p class="sub">仅用于演示，不向客户展示。请勿填写个人敏感信息。</p><textarea maxlength="300" class="input" rows="4" id="noteText" aria-label="内部备注">${esc(c.note)}</textarea>` +
          btn('saveNote', '保存备注', 'primary'),
      );
      break;
    case 'saveNote':
      c.note = $('noteText').value.trim();
      closeModal();
      side = 0;
      save();
      info();
      toast('备注已更新');
      break;
    case 'approve': {
      const a = data.approvals.find((a) => a.i === n),
        r = data.chats[n];
      dialog(
        '审批详情 · ' + a.id,
        item('申请人', a.actor) +
          item('客户／任务', r.name + ' / ' + r.task) +
          item('订单', r.no) +
          item('审批事项', a.type) +
          item(
            '影响范围',
            a.amount ? '¥' + (a.amount / 100).toFixed(2) + ' CNY' : '仅此订单的收货地址',
          ) +
          item('风险与依据', a.reason) +
          item('演示依据', a.amount ? 'KB-02 · v1.0' : 'KB-03 · v1.0') +
          item('状态', labels[a.status]) +
          item('演示有效期', '2026-12-23 18:00') +
          (a.status === 'pending'
            ? `<p class="sub">仅演示记录审批决定，不会执行退款或修改订单。</p><textarea class="input" id="comment" maxlength="500" rows="3" aria-label="审批意见" placeholder="填写意见，拒绝时必填"></textarea><div class="row">${btn(`record:${a.id}:rejected`, '拒绝', 'btn danger')}${btn(`record:${a.id}:approved`, '通过审批', 'primary')}</div>`
            : item('审批意见', esc(a.comment || '未填写'))),
      );
      m.dataset.version = a.version;
      break;
    }
    case 'record':
      if (!$('comment').value.trim() && w === 'rejected') {
        if (!$('rejectError'))
          $('comment').insertAdjacentHTML(
            'afterend',
            '<p id="rejectError" class="form-error" role="alert">拒绝审批时请填写理由。</p>',
          );
        $('comment').focus();
        return;
      }
      if (decide(v, +m.dataset.version, w, $('comment').value)) {
        closeModal();
        draw();
        toast('已记录模拟审批结果，未执行业务动作');
      } else toast('状态已变更，请刷新详情');
      break;
    case 'quick':
      data.quick = !data.quick;
      save();
      drawPage();
      break;
    case 'reset':
      dialog(
        '还原演示数据',
        '<p>将还原本标签页中的虚构会话、草稿、审批与工单。</p>' + btn('restore', '确认还原', 'primary'),
      );
      break;
    case 'restore':
      Desk.reset();
      page = 0;
      query = '';
      filter = 'all';
      enter(0);
      toast('已还原演示数据');
      break;
    case 'sample':
      toast('这是主操作反馈示例');
      break;
  }
}
const phrases = [
  '您好，很高兴为您服务。',
  '请稍等，我正在为您核实。',
  '感谢您的耐心等待。如有新进展，我会在这里回复您。',
];
document.addEventListener('click', (e) => {
  let el = e.target.closest('[data-do]');
  if (!el) return;
  if (e.detail > 1 && ['handoff', 'claim', 'finish', 'send'].includes(el.dataset.do)) return;
  try {
    handle(el.dataset.do);
  } catch (err) {
    toast(err.message);
  }
});
document.addEventListener('input', (e) => {
  const x = e.target;
  switch (x.id) {
    case 'search':
      query = x.value;
      list();
      break;
    case 'draft':
      chat().draft = x.value;
      save();
      break;
    case 'lookup':
      search = x.value;
      records();
      break;
    case 'kb':
      answers(x.value);
      break;
  }
});
document.addEventListener('keydown', (e) => {
  if (e.isComposing || e.keyCode === 229) return;
  if (e.key === 'Escape' && detail && !$('modal').open) handle('detail');
  if (
    e.target.id === 'draft' &&
    e.key === 'Enter' &&
    !e.shiftKey &&
    (data.quick || e.ctrlKey || e.metaKey)
  ) {
    e.preventDefault();
    $('dialogue').querySelector('[data-do="send"]')?.click();
  }
});
draw();
