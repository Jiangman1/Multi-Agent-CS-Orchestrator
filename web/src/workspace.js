'use strict';
const $ = (id) => document.getElementById(id),
  { data, save, transition, send, decide } = Desk;
const esc = (s) =>
  String(s ?? '').replace(
    /[&<>"']/g,
    (x) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[x],
  );
const ico = (name, size = 18) =>
  `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${icons[name] || ''}</svg>`;
const btn = (action, content, cls = 'btn', title = '') =>
  `<button class="${cls}" data-do="${action}" ${title ? `title="${title}" aria-label="${title}"` : ''}>${content}</button>`;
const ib = (action, name, label, size = 18) => btn(action, ico(name, size), 'ib', label);
const photo = (i, w = 40) =>
  `<img class="avatar" width="${w}" height="${w}" alt="" src="assets/photo${i}.webp">`;
const tag = (s, t = '') => `<span class="tag ${t}">${s}</span>`;
const modeName = { ai: 'AI 接待中', wait: '待接管', human: '人工接待', closed: '已结束' },
  tone = { ai: '', wait: 'warn', human: 'info', closed: 'neutral' };
const status = (c) => tag((c.mode === 'ai' ? ico('Bot', 14) : '') + modeName[c.mode], tone[c.mode]);
const empty = (msg) => `<div class="empty">${ico('Inbox', 30)}${msg}</div>`;
const vip = (c) => tag(ico('Crown', 13) + ' VIP ' + c.tier, 'warn');
const nav = [
  ['MessagesSquare', '工作台', '接待工作台'],
  ['TicketCheck', '工单', '工单中心'],
  ['ShieldCheck', '审批', '审批中心'],
  ['BookOpen', '知识库', '知识库'],
  ['Palette', '规范', '设计规范'],
  ['Settings', '设置', '工作台设置'],
];
const policy = [
  [
    '物流催单',
    '物流信息长时间未更新，如何处理？',
    '先核对订单和最近轨迹，必要时转人工联系承运方。预计送达时间不是承诺，不得在没有回执时声称已催件。',
    '我可以帮您转接人工客服，进一步核实包裹的派送进度。',
  ],
  [
    '退货退款',
    '申请退款后多久可以到账？',
    '区分已提交、审批通过、售后受理、渠道到账。仅引用权威回执，不承诺具体到账时间。',
    '退款到账进度请以原支付渠道通知为准，我可以协助您查询申请状态。',
  ],
  [
    '订单修改',
    '可以修改收货地址吗？',
    '变更前核对身份及订单状态，命中高风险规则需人工审批。不要在会话内索取完整地址。',
    '您可以先在订单详情页查看能否修改地址，请不要在聊天中发送完整住址。',
  ],
  [
    '售后咨询',
    '如何查询保修权益？',
    '根据对应商品信息与保修凭证核对，不依据相似商品推测保修时长。',
    '请在订单详情页查看该商品的售后服务与保修凭证。',
  ],
];
let page = 0,
  idx = 0,
  filter = 'all',
  query = '',
  side = 0,
  detail = false,
  room = true,
  tableFilter = 'all',
  search = '',
  tipStyle = 0,
  toastTimer;
const chat = () => data.chats[idx],
  pending = () => data.approvals.filter((a) => a.status === 'pending').length;
const labels = { pending: '待审批', approved: '已通过', rejected: '已拒绝' };
function toast(s) {
  $('toast').textContent = s;
  $('toast').classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('toast').classList.remove('show'), 2700);
}
function dialog(title, body) {
  const m = $('modal');
  m.innerHTML = `<div class="between dialog-head"><h2 id="dialogTitle">${title}</h2>${ib('close', 'X', '关闭')}</div><div class="dialog-body stack">${body}</div>`;
  if (!m.open) m.showModal();
}
const logo = `<svg width="38" height="38" viewBox="0 0 40 40" aria-hidden="true"><path fill="#46dfc5" d="M6 5h20a8 8 0 0 1 8 8v12a8 8 0 0 1-8 8H15L5 38l1-9a8 8 0 0 1-3-6V9a4 4 0 0 1 3-4Z"/><path fill="none" stroke="#10283a" stroke-width="3.2" stroke-linecap="round" d="M11 16v3a8 8 0 0 0 16 0v-3"/><path fill="white" d="M32 0q1.4 7 8 8-7 1-8 8-1-7-8-8 7-1 8-8Z"/></svg>`;
function draw() {
  $('app').className = `${room ? 'room' : ''} ${detail ? 'details' : ''}`;
  $('app').innerHTML =
    `<aside class="rail"><div class="logo">${logo}</div>${nav.map(([icon, n, title], i) => btn('page:' + i, ico(icon, 21) + `<span>${n}</span>`, `nav ${i === page ? 'on' : ''} ${i === 4 ? 'push' : ''}`, title)).join('')}</aside>
  <header><div class="row"><strong class="brand">云桥客服</strong><span class="divider"></span><h2>${nav[page][2]}</h2></div><div class="tools">${tag('演示环境', 'neutral demo')}${btn('online', `<i class="dot ${data.online ? '' : 'off'}"></i>${data.online ? '在线接待' : '忙碌'}${ico('ChevronDown', 14)}`, 'online')}${btn('alerts', ico('Bell', 19) + (pending() ? '<i></i>' : ''), 'ib alert', '消息中心')}<span class="divider"></span>${btn('page:5', `${photo(7, 32)}<strong>陈知夏</strong>${ico('ChevronDown', 14)}`, 'operator', '坐席设置')}</div></header>
  ${page === 0 ? `<main class="desk"><section class="sessions"><div class="list-head"><div class="between"><div class="row"><h3>会话列表</h3>${tag(data.chats.length, 'neutral')}</div>${ib('filter', 'SlidersHorizontal', '筛选会话', 17)}</div><label class="field">${ico('Search', 17)}<input aria-label="搜索会话" id="search" type="search" value="${esc(query)}" placeholder="搜索客户、会话或订单号"></label><div id="filters" class="between"></div></div><div id="list" class="scroll"></div></section><section id="dialogue"></section><aside id="info"></aside><div class="veil" data-do="detail"></div></main>` : `<main class="page scroll" id="page"></main>`}`;
  if (page === 0) {
    list();
    drawChat();
    info();
  } else drawPage();
}
function list() {
  const all = data.chats,
    unread = all.filter((c) => c.unread).length;
  $('filters').innerHTML = [
    ['all', '全部'],
    ['unread', `未读 ${unread}`],
    ['wait', '待接管'],
    ['human', '人工'],
  ]
    .map(([v, n]) => btn('filter:' + v, n, 'chip ' + (filter === v ? 'active' : '')))
    .join('');
  if (filter === 'ai' || filter === 'closed')
    $('filters').innerHTML =
      btn('filter:all', '全部', 'chip') + btn('filter', modeName[filter] + ' · 筛选中', 'chip active');
  $('list').innerHTML =
    all
      .filter(
        (c) =>
          (filter === 'all' || filter === c.mode || (filter === 'unread' && c.unread)) &&
          [c.name, c.type, c.no, c.customer, ...c.messages.map((m) => m.text)]
            .join(' ')
            .toLowerCase()
            .includes(query.trim().toLowerCase()),
      )
      .map((c) => {
        const last = c.messages.filter((m) => m.from !== 'system').at(-1);
        return btn(
          'select:' + c.i,
          `<span class="face">${photo(c.i, 41)}${c.unread ? `<b>${c.unread}</b>` : ''}</span><div class="grow"><div class="between"><strong>${c.name}</strong><small>${c.time}</small></div><div class="clip preview">${esc(last.text)}</div><div class="row metadata">${tag({ ai: 'AI 接待', human: '人工接待', wait: '待接管', closed: '已结束' }[c.mode], tone[c.mode])}<small>${c.type}</small></div></div>`,
          'session ' + (c.i === idx ? 'selected' : ''),
        );
      })
      .join('') || empty('暂无匹配会话');
}
const product = (c, mini = false) =>
  btn(
    'order',
    `<img width="${mini ? 50 : 60}" height="${mini ? 50 : 60}" src="assets/photo8.webp" alt="石墨灰头戴式耳机"><span class="grow"><strong>AirWave Pro 无线降噪耳机</strong><small>石墨灰 / 标准版${mini ? '　× 1' : ''}</small>${mini ? '' : '<b>¥899.00</b>'}</span>${mini ? '' : ico('ChevronRight', 16)}`,
    mini ? 'product mini' : 'product',
  );
function message(m, c) {
  const agent = m.from === 'ai',
    user = m.from === 'user';
  if (m.from === 'system') return `<div class="notice">${esc(m.text)}</div>`;
  return `<article class="msg ${user ? 'in' : 'out'}">${agent ? `<div class="robot">${ico('Bot', 22)}</div>` : photo(user ? c.i : 7, 35)}<div class="content"><div class="speaker">${user ? c.name : agent ? '云桥 AI 助手' : '陈知夏'}${m.time ? ` · ${m.time}` : ''}</div><div class="bubble">${esc(m.text)}</div>${m.product ? product(c) : ''}</div></article>`;
}
function drawChat() {
  const c = chat(),
    human = c.mode === 'human',
    wait = c.mode === 'wait',
    ai = c.mode === 'ai';
  const op = ai
    ? btn('handoff', ico('Headset', 17) + '一键转人工', 'primary transfer')
    : wait
      ? btn('claim', ico('UserRound', 16) + '接管会话', 'primary transfer')
      : human
        ? btn('end', '结束会话')
        : tag('会话已归档', 'neutral');
  $('dialogue').innerHTML =
    `<div class="chat-head between"><div class="row">${btn('back', ico('ArrowLeft'), 'ib back', '返回会话列表')}<h2>${c.name}</h2>${status(c)}</div><div class="row">${op}${btn('detail', ico('PanelRight'), 'ib detail-btn', '客户信息')}${ib('more', 'Ellipsis', '更多会话操作', 21)}</div></div>
  <div id="flow" role="log" class="scroll"><div class="time">今天　${['14:30', '14:25', '14:23', '14:19', '14:14', '14:06', '13:52'][c.i]}</div>${c.messages.map((m) => message(m, c)).join('')}</div>
  ${wait ? `<div class="queue between"><div><b>已转入人工队列</b><p class="sub">${c.ticket} · 自动回复已暂停，等待坐席接管</p></div>${btn('ticket:' + idx, '查看工单', 'btn')}</div>` : c.mode === 'closed' ? '<div class="queue sub">会话已结束，仅可查看历史消息。</div>' : `<section class="editor"><div class="suggest"><div class="between"><div class="row"><strong>${ico('Sparkles', 16)} AI 建议回复</strong>${ib('refresh', 'RefreshCw', '切换推荐话术', 14)}</div>${btn('apply', '采用' + ico('CornerDownLeft', 14), 'link')}</div><p id="tip">${esc(c.tip)}</p></div><div class="compose"><div class="between"><div class="row">${ib('phrases', 'MessageSquareText', '快捷回复')}${ib('pick', 'ShoppingBag', '引用商品')}${ib('policies', 'BookOpen', '引用知识库')}${ib('note', 'FileText', '添加内部备注')}</div><small>${ai ? 'AI 辅助接待' : '人工接待中'}</small></div><textarea id="draft" maxlength="4000" aria-label="回复内容" placeholder="输入回复内容，或选择上方建议…">${esc(c.draft)}</textarea><div class="row sendbar"><small>${data.quick ? 'Enter' : 'Ctrl + Enter'} 发送</small>${btn('send', `${human ? '发送' : '接管并发送'} ${ico('SendHorizontal', 15)}`, 'primary')}</div></div></section>`}`;
  tipStyle = 0;
  const flow = $('flow');
  flow.scrollTop = flow.scrollHeight;
}
function item(label, value) {
  return `<div class="between item"><span>${label}</span><div class="v">${value}</div></div>`;
}
function info() {
  const c = chat();
  $('info').innerHTML =
    `<div class="tabs row">${btn('side:0', '客户信息', side === 0 ? 'chosen' : '')}${btn('side:1', 'Agent 轨迹', side === 1 ? 'chosen' : '')}${btn('detail', ico('X'), 'ib detail-btn', '关闭客户信息')}</div><div class="side-scroll scroll">${side === 0 ? profile(c) : trace(c)}</div>`;
}
function profile(c) {
  return `<section class="profile"><div class="row profile-name">${photo(c.i, 46)}<div><div class="row"><h3>${c.name}</h3>${vip(c)}</div><div class="row sub">ID: ${c.customer}${ib('copy:customer', 'Copy', '复制客户编号', 14)}</div></div></div><div class="row chips">${tag('商城 App', 'neutral')}${tag(c.count >= 5 ? '高价值客户' : '新客', 'info')}${tag(c.type, 'neutral')}</div><div class="metrics">${[
    ['累计消费', '¥' + c.total.toLocaleString('en-US')],
    ['历史订单', c.count],
    ['售后次数', (c.i % 3) + 1],
  ]
    .map(([n, v]) => `<div><small>${n}</small><b>${v}</b></div>`)
    .join('')}</div></section>
  <section><div class="between side-title"><h3>${ico('ShoppingBag')}关联订单</h3>${btn('order', '详情' + ico('ChevronRight', 14), 'link')}</div><div class="order-card"><div class="between"><div class="row sub">${c.no}${ib('copy:no', 'Copy', '复制订单号', 14)}</div>${tag(c.order, c.order === '运输中' ? '' : c.order === '售后中' ? 'warn' : 'neutral')}</div>${product(c, true)}<div class="between"><small>实付金额</small><b>${c.order === '待付款' ? '未支付' : '¥899.00'}</b></div></div></section>
  <section><div class="between side-title"><h3>${ico('Truck')}物流动态</h3>${c.i === 0 ? btn('shipping', '全部轨迹' + ico('ChevronRight', 14), 'link') : ''}</div>${shipping(c, false)}</section>
  <section><div class="between side-title"><h3>${ico('FileText')}内部备注</h3>${btn('note', c.note ? '编辑' : '添加', 'link')}</div><p class="sub note">${esc(c.note || '暂未添加备注')}</p></section>`;
}
function timeline(rows) {
  return `<div class="timeline">${rows.map(([a, b]) => `<div><b>${a}</b><small>${b}</small></div>`).join('')}</div>`;
}
function shipping(c, full) {
  if (c.i !== 0)
    return `<p class="sub">${c.order === '已签收' ? '包裹已签收' : '暂无可展示的物流轨迹'}</p>`;
  return (
    `<p class="sub courier">顺丰速运　SF14382960175 ${ib('copy:shipping', 'Copy', '复制运单号', 14)}</p>` +
    timeline(
      [
        ['快件已到达杭州转运中心', '12-22　11:26'],
        ['快件已从上海分拨中心发出', '12-22　06:42'],
        ['上海分拨中心已收件', '12-21　19:28'],
        ['商家已发货', '12-21　18:50'],
      ].slice(0, full ? 4 : 2),
    )
  );
}
function trace(c) {
  const steps =
    c.i === 0
      ? [
          ['意图规划', '物流查询 · 只读任务'],
          ['订单 Agent', '已核实订单，取得运单引用'],
          ['物流 Agent', '最近轨迹：杭州转运中心'],
          ['结果校验', '预计送达时间非承诺时间'],
          ['回复生成', '只读查询完成'],
        ]
      : [
          ['意图规划', c.type],
          ['订单 Agent', c.order],
          ['业务校验', '按当前流程展示已知状态'],
        ];
  return `<section><div class="side-title between"><h3>任务执行轨迹</h3>${tag('演示记录', 'neutral')}</div>${item('任务编号', c.task)}${item('会话编号', c.id)}${item('当前接待', modeName[c.mode])}</section><section>${timeline([...steps, ...(c.ticket ? [[`工单 ${c.ticket}`, modeName[c.mode]]] : [])])}</section><section class="sub">轨迹仅展示阶段摘要，不包含内部提示词、授权凭据或原始工作流状态。</section>`;
}
function drawPage() {
  const root = $('page');
  if (page <= 2) {
    const approval = page === 2;
    root.innerHTML = `<div class="wrap"><div class="between pagetitle"><div><h1>${approval ? '审批队列' : '人工服务工单'}</h1><p class="sub">${approval ? '审批仅记录决定，不代表业务动作已成功。' : '转入人工后，自动回复暂停，由坐席接管。'}</p></div>${tag(approval ? `待审批 ${pending()}` : `待接管 ${data.chats.filter((c) => c.mode === 'wait').length}`, 'warn')}</div><div class="card"><div class="between querybar"><div class="row">${Object.entries(
      approval
        ? { all: '全部', ...labels }
        : { all: '全部', wait: '待接管', human: '处理中', closed: '已解决' },
    )
      .map(([v, n]) => btn('state:' + v, n, 'chip ' + (v === tableFilter ? 'active' : '')))
      .join(
        '',
      )}</div><label class="field">${ico('Search', 16)}<input id="lookup" aria-label="搜索编号或客户" placeholder="搜索编号或客户" value="${esc(search)}"></label></div><div id="records" class="scroll"></div></div></div>`;
    records();
    return;
  }
  if (page === 3) {
    root.innerHTML = `<div class="wrap"><div class="pagetitle"><h1>服务知识库</h1><div class="sub">演示政策 · 引用前请核对适用订单与政策版本。</div></div><label class="field knowledge">${ico('Search')}<input id="kb" aria-label="搜索知识" placeholder="查找物流、退款、订单等问题"></label><div class="grid" id="answers"></div></div>`;
    answers('');
    return;
  }
  if (page === 4) {
    root.innerHTML = design();
    return;
  }
  root.innerHTML = `<div class="wrap"><h1 class="pagetitle">接待偏好</h1><div class="card settings"><div class="row">${photo(7, 44)}<div><h3>陈知夏</h3><p class="sub">电商客服组 · 演示坐席</p></div></div>${item('接待状态', btn('online', data.online ? '在线接待' : '忙碌'))}${item('发送快捷键', btn('quick', data.quick ? 'Enter' : 'Ctrl + Enter'))}${item('演示数据', btn('reset', '还原初始示例'))}<p class="sub">此版本仅在当前标签页保存演示状态。未连接真实客户、坐席、审批与售后服务，请勿输入真实个人信息。切换忙碌不会关闭已有会话。</p></div></div>`;
}
function records() {
  const a = page === 2;
  let rows = a ? data.approvals : data.chats.filter((c) => c.ticket);
  rows = rows.filter(
    (r) =>
      (tableFilter === 'all' || tableFilter === (a ? r.status : r.mode)) &&
      [r.ticket, r.id, data.chats[r.i].name, data.chats[r.i].no]
        .join(' ')
        .toLowerCase()
        .includes(search.toLowerCase()),
  );
  $('records').innerHTML = rows.length
    ? `<table><thead><tr>${[a ? '审批编号' : '工单编号', '客户', '关联订单', '业务类型', '当前状态', '操作'].map((t) => `<th>${t}</th>`).join('')}</tr></thead><tbody>${rows
        .map((r) => {
          let c = data.chats[r.i];
          return `<tr><td>${a ? r.id : r.ticket}</td><td><div class="row">${photo(c.i, 28)}${c.name}</div></td><td>${c.no}</td><td>${r.type}</td><td>${a ? tag(labels[r.status], r.status === 'pending' ? 'warn' : r.status === 'approved' ? '' : 'neutral') : tag({ wait: '待接管', human: '处理中', closed: '已解决' }[c.mode], tone[c.mode])}</td><td>${btn((a ? 'approve:' : 'ticket:') + r.i, a ? '审批详情' : '查看工单', 'link')}</td></tr>`;
        })
        .join('')}</tbody></table>`
    : empty('没有匹配记录');
}
function answers(q) {
  $('answers').innerHTML =
    policy
      .map(([type, title, answer], i) =>
        [type, title, answer].join('').includes(q.trim())
          ? `<article class="card stack"><div class="between">${tag(type)}<small>KB-0${i + 1} · v1.0</small></div><h3>${title}</h3><p>${answer}</p><div>${btn('use:' + i, '引用至 ' + chat().name + ' 的草稿', 'link')}</div></article>`
          : '',
      )
      .join('') || empty('暂无匹配知识');
}
function design() {
  return `<div class="wrap kit"><div class="pagetitle"><div class="row"><h1>云桥设计系统</h1>${tag('v1.0')}</div><p class="sub">面向高频接待、跨角色协作与风险审批的界面规范</p></div><div class="card stack"><h3>01　颜色与语义</h3><div class="palette">${[
    ['brand', '主操作'],
    ['brand-hover', '悬停'],
    ['ink', '标题'],
    ['body', '正文'],
    ['muted', '辅助'],
    ['success', '完成'],
    ['warn', '待处理'],
    ['danger', '错误'],
    ['base', '画布'],
    ['line', '分隔'],
  ]
    .map(
      ([v, n]) =>
        `<button data-do="color:${v}"><i style="background:var(--${v})"></i>${n}<small>${getComputedStyle(
          document.documentElement,
        )
          .getPropertyValue('--' + v)
          .trim()}</small></button>`,
    )
    .join(
      '',
    )}</div><small>点击色样复制变量。状态同时使用文本和色彩，资金结果以权威回执为准。</small></div><div class="grid">
  <article class="card stack"><h3>02　字号与层级</h3><h1>页面标题　22 / 600</h1><h2>会话标题　18 / 600</h2><h3>区块标题　16 / 600</h3><p>正文与消息　14 / 400</p><small>时间和辅助信息　12 / 400</small></article>
  <article class="card stack"><h3>03　间距、圆角与布局</h3>${[4, 8, 12, 16, 20, 24, 32].map((s) => `<div class="row ruler"><span style="width:${s * 4}px"></span>${s} px</div>`).join('')}<small>控件 6–9px，面板 13px。窄屏将客户资料移入抽屉，手机单列切换会话。</small></article>
  <article class="card stack"><h3>04　操作与表单</h3><div class="row">${btn('sample', '主操作', 'primary')}${btn('sample', '次操作')}<button class="btn" disabled>不可用</button></div><label class="field">${ico('Search')}<input aria-label="控件示例" placeholder="聚焦查看输入状态"></label><p class="sub">同一区域只突出一个主要操作。转人工无需二次确认；拒绝审批必须写明理由。</p></article>
  <article class="card stack"><h3>05　状态与图标</h3><div class="row chips">${Object.keys(modeName)
    .map((mode) => status({ mode }))
    .join(
      '',
    )}</div><div class="row">${nav.map((n) => ico(n[0], 20)).join('')}</div><div class="row">${tag('待审批', 'warn')}${tag('已通过')}${tag('请求未确认', 'bad')}</div><p class="sub">图标使用 16–22px 线性样式，图标按钮带文字提示。空结果保留筛选项，未知状态不显示为成功。</p></article>
  <article class="card stack"><h3>06　键盘与可访问性</h3><p>Tab 切换控件，Enter 激活按钮，Esc 关闭对话框。输入法选字时不触发发送；可在设置切换发送组合键。尊重系统减少动效设置。</p></article>
  <article class="card stack"><h3>07　反馈与风险</h3><p>AI 建议始终先写入草稿。转人工后保留上下文及草稿，等待接管时禁止发送。审批、动作受理与到账是三种状态，不能相互替代。</p></article></div></div>`;
}
