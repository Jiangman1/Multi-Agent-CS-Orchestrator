// Customer chat page tests. Run from web: node --test tests/chat.test.cjs (needs jsdom@26 devDependency).

const { test } = require('node:test');

const assert = require('node:assert/strict');

const { JSDOM } = require('jsdom');

const fs = require('node:fs');

const path = require('node:path');

const http = require('node:http');

const root = path.resolve(__dirname, '..');



async function createDom() {

  const html = fs.readFileSync(path.join(root, 'chat.html'), 'utf8');

  const dom = new JSDOM(html, { url: 'http://127.0.0.1/chat.html', runScripts: 'outside-only', pretendToBeVisual: true });

  const w = dom.window, d = w.document;

  const errors = [];

  w.addEventListener('error', (e) => errors.push(e.message));

  w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };

  w.HTMLDialogElement.prototype.close = function () { this.open = false; };

  // jsdom windows have no fetch; inject Node's native fetch so the page can call the mock backend.

  w.fetch = (...args) => globalThis.fetch(...args);

  w.crypto = w.crypto || globalThis.crypto;

  w.eval(fs.readFileSync(path.join(root, 'src/chat.js'), 'utf8'));

  // jsdom fires DOMContentLoaded asynchronously; wait for the page to boot.

  if (d.readyState === 'loading') await new Promise((resolve) => d.addEventListener('DOMContentLoaded', resolve, { once: true }));

  await new Promise((r) => setTimeout(r, 10));

  return { dom, w, d, errors };

}



function send(d, w, text) {

  const input = d.getElementById('messageInput');

  input.value = text;

  d.getElementById('chatForm').dispatchEvent(new w.Event('submit', { bubbles: true, cancelable: true }));

}



const wait = (ms) => new Promise((r) => setTimeout(r, ms));



test('离线示例模式：发送订单物流问题得到核实回答并展示来源标签', async () => {

  const { w, d, errors } = await createDom();

  send(d, w, '查一下订单 O-202612200000 的物流');

  await wait(400);

  const msgs = d.querySelectorAll('#messages .msg');

  // greeting + user message + bot answer

  assert.equal(msgs.length, 3);

  assert.equal(msgs[1].querySelector('.bubble').textContent, '查一下订单 O-202612200000 的物流');

  const text = msgs[2].querySelector('.bubble').textContent;

  assert.match(text, /O-202612200000/);

  assert.match(msgs[2].textContent, /已核实回答/);

  assert.match(msgs[2].textContent, /来源：平台-订单/);

  // Agent output is rendered as text, never HTML.

  assert.equal(msgs[1].querySelectorAll('.bubble *').length, 0);

  assert.deepEqual(errors, []);

});



test('离线示例模式：缺实体时澄清；售后写请求绝不宣称已退款', async () => {

  const { w, d, errors } = await createDom();

  send(d, w, '我要退款');

  await wait(350);

  let bot = Array.from(d.querySelectorAll('#messages .msg.bot .bubble'));

  assert.match(bot[bot.length - 1].textContent, /订单编号/);



  send(d, w, '我要退款 订单 O-202612200000 退款 299元');

  await wait(350);

  bot = Array.from(d.querySelectorAll('#messages .msg.bot .bubble'));

  const last = bot[bot.length - 1].textContent;

  assert.match(last, /人工审核/);

  assert.doesNotMatch(last, /退款成功|已到账/);

  assert.match(d.getElementById('ticketBody').textContent, /工单/);

  assert.deepEqual(errors, []);

});



test('离线示例模式：转人工展示工单，新对话清空消息', async () => {

  const { w, d, errors } = await createDom();

  send(d, w, '转人工');

  await wait(350);

  assert.match(d.getElementById('ticketBody').textContent, /人工客服/);

  d.getElementById('btnReset').click();

  assert.equal(d.querySelectorAll('#messages .msg').length, 1);

  assert.deepEqual(errors, []);

});



test('离线示例模式：XSS 文本被转义（只渲染文本节点）', async () => {

  const { w, d } = await createDom();

  send(d, w, '<img src=x onerror=alert(1)> 订单 O-202612200000');

  await wait(350);

  assert.equal(d.querySelectorAll('#messages img').length, 0);

  assert.match(d.querySelector('#messages .msg.user .bubble').textContent, /<img src=x/);

});



// ---- 后端连接模式：用真实 HTTP 服务器模拟后端 ----

function mockBackend() {

  return new Promise((resolve) => {

    let taskCalls = 0;

    const server = http.createServer((req, res) => {

      const url = new URL(req.url, 'http://x');

      const sendJson = (code, body) => { res.writeHead(code, { 'content-type': 'application/json' }); res.end(JSON.stringify(body || {})); };

      if (req.method === 'GET' && url.pathname === '/health') return sendJson(200, { status: 'ready' });

      if (req.method === 'POST' && url.pathname === '/api/chat') {

        if (!req.headers.authorization || req.headers.authorization !== 'Bearer test-token') return sendJson(401, { code: 'UNAUTHENTICATED', message: '登录态无效', retryable: false });

        if (!req.headers['idempotency-key']) return sendJson(422, { code: 'VALIDATION_ERROR', message: '缺少幂等键' });

        let raw = '';

        req.on('data', (c) => (raw += c));

        req.on('end', () => {

          const body = JSON.parse(raw);

          if (body.message === '触发失败') return sendJson(403, { code: 'FORBIDDEN', message: '仅客户可创建任务' });

          sendJson(202, { task_id: 't_mock_1', conversation_id: 'cv_mock_1', status: 'queued', trace_id: 'tr_mock' });

        });

        return;

      }

      if (req.method === 'GET' && url.pathname === '/api/tasks/t_mock_1') {

        taskCalls++;

        if (taskCalls === 1) return sendJson(200, { task_id: 't_mock_1', status: 'running', resolution: null, last_event_id: 1, evidence: [], branches: [{ step_id: 's1', branch: 'order', status: 'ok' }, { step_id: 's2', branch: 'logistics', status: 'running' }] });

        return sendJson(200, { task_id: 't_mock_1', status: 'completed', resolution: 'answered', last_event_id: 3, evidence: [{ source: '平台-订单' }], branches: [{ step_id: 's1', branch: 'order', status: 'ok' }, { step_id: 's2', branch: 'logistics', status: 'ok' }], answer: '订单 O-202612200000 当前状态：已创建。' });

      }

      if (req.method === 'GET' && url.pathname === '/api/tasks/t_handoff') {

        return sendJson(200, { task_id: 't_handoff', status: 'handed_off', resolution: 'manual_handoff', last_event_id: 3, evidence: [], branches: [], ticket_id: 'tk_mock_1' });

      }

      if (req.method === 'POST' && url.pathname === '/api/chat') return sendJson(202, {});

      return sendJson(404, { code: 'NOT_FOUND', message: 'not found' });

    });

    server.listen(0, '127.0.0.1', () => resolve({ server, port: server.address().port }));

  });

}



async function connectDom(port) {

  const { w, d, errors } = await createDom();

  d.getElementById('btnSettings').click();

  d.getElementById('apiBase').value = 'http://127.0.0.1:' + port;

  d.getElementById('apiToken').value = 'test-token';

  d.getElementById('btnConnect').click();

  await wait(300);

  return { w, d, errors };

}



test('后端模式：健康检查后连接成功，发送消息轮询任务并展示进度/回答', async () => {

  const { server, port } = await mockBackend();

  try {

    const { w, d, errors } = await connectDom(port);

    assert.match(d.getElementById('connState').textContent, /已连接后端/);

    send(d, w, '查一下订单 O-202612200000 的物流');

    await wait(900);

    const bubbles = d.querySelectorAll('#messages .msg.bot .bubble');

    const last = bubbles[bubbles.length - 1].textContent;

    assert.match(last, /O-202612200000/);

    assert.match(d.getElementById('messages').textContent, /已核实回答/);

    assert.deepEqual(errors, []);

  } finally {

    server.close();

  }

});



test('后端模式：401 令牌错误给出可操作提示；403 显示服务端消息', async () => {

  const { server, port } = await mockBackend();

  try {

    const bad = await createDom();

    bad.d.getElementById('btnSettings').click();

    bad.d.getElementById('apiBase').value = 'http://127.0.0.1:' + port;

    bad.d.getElementById('apiToken').value = 'bad-token';

    bad.d.getElementById('btnConnect').click();

    await wait(300);

    // 401: mock /api/chat rejects wrong token.

    send(bad.d, bad.w, '查一下订单 O-202612200000');

    await wait(400);

    assert.match(bad.d.getElementById('messages').textContent, /登录令牌无效或已过期/);

    // 403: valid token but service returns FORBIDDEN with message.

    const ok = await connectDom(port);

    send(ok.d, ok.w, '触发失败');

    await wait(400);

    assert.match(ok.d.getElementById('messages').textContent, /仅客户可创建任务/);

  } finally {

    server.close();

  }

});



test('后端模式：后端不可达时显示连接失败并保持离线示例模式', async () => {

  const { w, d } = await createDom();

  d.getElementById('btnSettings').click();

  d.getElementById('apiBase').value = 'http://127.0.0.1:1';

  d.getElementById('apiToken').value = 'test-token';

  d.getElementById('btnConnect').click();

  await wait(600);

  assert.match(d.getElementById('connHint').textContent, /无法连接后端/);

  assert.match(d.getElementById('connState').textContent, /离线示例模式/);

});

