'use strict';
// The offline sandbox never sends customer data. Storage is per tab, for fictional fixtures only.
window.Desk = (() => {
  const storageKey = 'yunqiao.desk.demo.v1';
  const members = [
    [
      '林小满',
      '物流催单',
      '14:32',
      'ai',
      0,
      '明天要出差，能帮我催一下吗？',
      '运输中',
      '您好，我昨天买的耳机，怎么还没到呀？',
      '您好，您购买的耳机已由顺丰速运发出，目前已到达杭州转运中心，预计今天 18:00 前送达。',
      '理解您出差前着急收货的心情。我可以为您转接人工客服，协助联系快递核实派送进度。',
    ],
    [
      '陈宇航',
      '退货退款',
      '14:29',
      'wait',
      2,
      '退款申请提交后多久能到账？',
      '售后中',
      '我已经申请退款了。',
      '申请已提交，正在等待审核。',
      '退款申请已进入审核流程，实际到账时间请以支付渠道的通知为准。',
    ],
    [
      '橘子汽水',
      '商品咨询',
      '14:26',
      'ai',
      1,
      '请问这款耳机有白色吗？',
      '待付款',
      '你好，想问一下耳机的颜色。',
      '您好，已为您找到这款耳机。',
      '可以在商品详情页的颜色选项里查看当前在售配色，库存以提交订单时为准。',
    ],
    [
      '周先生',
      '发票申请',
      '14:21',
      'human',
      0,
      '发票抬头可以改成公司吗？',
      '已签收',
      '你好，需要开票。',
      '您好，请问需要哪种类型的发票？',
      '请您在订单页选择申请开票，查看是否支持修改发票抬头。请勿在聊天中发送完整税号。',
    ],
    [
      '夏日微风',
      '订单修改',
      '14:16',
      'wait',
      1,
      '还没发货，想修改收货地址',
      '待发货',
      '你好，地址写错了。',
      '请先不要在聊天中发送详细住址。',
      '发货前可在订单详情页查看是否支持修改，变更需核验身份和当前订单状态。',
    ],
    [
      '许嘉明',
      '售后咨询',
      '14:08',
      'ai',
      0,
      '耳机的保修期是多久？',
      '已签收',
      '想咨询一下售后保障。',
      '您好，请问具体想了解哪方面？',
      '请以商品详情和订单对应的保修凭证为准，我可以为您转接售后专员。',
    ],
    [
      '毛球饲养员',
      '物流查询',
      '13:56',
      'closed',
      0,
      '好的，已经收到了，谢谢！',
      '已签收',
      '请问我的快递到了吗？',
      '物流显示包裹已签收，请您核对。',
      '感谢您的确认，祝您生活愉快。',
    ],
  ];
  const now = () => new Date().toTimeString().slice(0, 5);
  const make = () => {
    const chats = members.map(
      ([name, type, time, mode, unread, last, order, greeting, reply, tip], i) => ({
        i,
        name,
        type,
        time,
        mode,
        unread,
        order,
        tip,
        version: 1,
        customer: 'CU' + (230861 + i * 93),
        id: 'cv_' + (81001 + i),
        task: 't_' + (50211 + i),
        no: '20261221' + (1032856 + i * 37),
        tier: [3, 2, 1, 2, 3, 2, 1][i],
        total: [4680, 3260, 899, 2778, 6590, 3190, 1198][i],
        count: [12, 8, 2, 7, 19, 9, 4][i],
        messages: [
          { from: 'user', text: greeting },
          { from: 'ai', text: reply, product: i === 0 },
          { from: 'user', text: last },
        ],
        draft: '',
        ticket: ['human', 'wait'].includes(mode) ? 'TK-102' + i : null,
      }),
    );
    const approvals = [
      {
        id: 'AP-1098',
        i: 1,
        type: '退款申请',
        amount: 89900,
        reason: '原路退款需审核，退件已签收',
        status: 'pending',
        version: 2,
        actor: '售后组 · 宋青',
      },
      {
        id: 'AP-1085',
        i: 4,
        type: '修改地址',
        reason: '订单关键信息变更，核验发货状态',
        status: 'pending',
        version: 1,
        actor: '售后组 · 张明',
      },
      {
        id: 'AP-1080',
        i: 6,
        type: '退款申请',
        amount: 89900,
        reason: '客户已收到商品，撤销退款诉求',
        status: 'rejected',
        comment: '客户已签收',
        version: 2,
        actor: '售后组 · 宋青',
      },
    ];
    return { chats, approvals, online: true, quick: false, muted: false };
  };
  function read() {
    try {
      return JSON.parse(sessionStorage.getItem(storageKey)) || make();
    } catch {
      return make();
    }
  }
  const data = read();
  function save() {
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(data));
    } catch {
      /* session storage may be unavailable when opened as a file */
    }
  }
  function transition(c, action) {
    const map = {
      handoff: ['ai', 'wait', '已转入人工队列，智能自动回复已暂停。'],
      claim: ['wait', 'human', '坐席陈知夏已接管会话。'],
      end: ['human', 'closed', '会话已结束，关联工单已解决。'],
    };
    const op = map[action];
    if (!op || c.mode !== op[0]) return false;
    if (action === 'claim' && !data.online) throw Error('当前为忙碌状态，请切换至在线接待。');
    if (action === 'end' && data.approvals.some((a) => a.i === c.i && a.status === 'pending'))
      throw Error('关联审批仍待处理，暂不能结束会话。');
    if (action === 'handoff') c.ticket = 'TK-' + (1061 + c.i);
    c.messages.push({ from: 'system', text: op[2], time: now() });
    c.mode = op[1];
    c.version++;
    c.unread = 0;
    c.time = now();
    save();
    return true;
  }
  function send(c, text) {
    if (c.mode !== 'human' || !text.trim() || text.length > 4000) return false;
    c.messages.push({ from: 'staff', text: text.trim(), time: now() });
    c.time = now();
    c.draft = '';
    save();
    return true;
  }
  function decide(id, version, decision, comment) {
    const a = data.approvals.find((x) => x.id === id);
    if (
      !a ||
      a.status !== 'pending' ||
      a.version !== version ||
      !['approved', 'rejected'].includes(decision) ||
      (!comment.trim() && decision === 'rejected')
    )
      return false;
    Object.assign(a, { status: decision, version: version + 1, comment: comment.trim() });
    save();
    return true;
  }
  // Integration seam only. Never fall back to fake success on transport failure.
  function apiClient(auth, base = '') {
    async function post(path, body, key, signal) {
      if (!key) throw Error('缺少幂等键');
      const token = await auth();
      if (!token) throw Error('请重新登录');
      const r = await fetch(base + path, {
        method: 'POST',
        signal,
        headers: {
          Authorization: 'Bearer ' + token,
          'Content-Type': 'application/json',
          'Idempotency-Key': key,
        },
        body: JSON.stringify(body),
      });
      if (!r.ok) throw Object.assign(Error('请求未确认，需重新查询状态'), { status: r.status });
      return r.json();
    }
    return {
      claim: (ticket, version, key, signal) =>
        post('/api/tickets/' + encodeURIComponent(ticket) + '/claim', { version }, key, signal),
      routing: async (id, signal) => {
        const token = await auth();
        if (!token) throw Error('请重新登录');
        const r = await fetch(base + '/api/conversations/' + encodeURIComponent(id) + '/routing', {
          headers: { Authorization: 'Bearer ' + token },
          signal,
        });
        if (!r.ok) throw Error('无法核实接待状态');
        return r.json();
      },
      handoff: (c, key, signal) =>
        post(
          '/api/conversations/' + encodeURIComponent(c.id) + '/handoff',
          { task_id: c.task, version: c.version, reason: 'operator_requested' },
          key,
          signal,
        ),
      decide: (id, body, key, signal) =>
        post('/api/approvals/' + encodeURIComponent(id) + '/decision', body, key, signal),
    };
  }
  return {
    data,
    save,
    transition,
    send,
    decide,
    apiClient,
    reset() {
      Object.assign(data, make());
      save();
    },
  };
})();
