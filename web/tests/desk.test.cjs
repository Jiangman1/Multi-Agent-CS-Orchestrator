// Run from web with node --test tests/desk.test.cjs after installing jsdom@26 as a test-only dependency.
const { test } = require('node:test'),
  assert = require('node:assert/strict'),
  { JSDOM } = require('jsdom'),
  fs = require('node:fs'),
  path = require('node:path');
const root = path.resolve(__dirname, '..');
function create() {
  const dom = new JSDOM(fs.readFileSync(path.join(root, 'index.html'), 'utf8'), {
    runScripts: 'outside-only',
    url: 'http://127.0.0.1/',
  });
  const w = dom.window,
    d = w.document,
    errors = [];
  w.addEventListener('error', (e) => errors.push(e.message));
  w.matchMedia = () => ({ matches: false });
  w.HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  w.HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
  w.eval(
    Array.from(d.querySelectorAll('script[src]'), (src) =>
      fs.readFileSync(path.join(root, src.getAttribute('src')), 'utf8'),
    ).join('\n'),
  );
  const click = (v) => {
    const b =
      d.querySelector(`dialog[open] [data-do="${v}"]`) || d.querySelector(`#app [data-do="${v}"]`);
    assert.ok(b, v);
    b.click();
    assert.deepEqual(errors, []);
  };
  return {
    w,
    d,
    click,
    data: w.Desk.data,
    input(id, text) {
      const el = d.getElementById(id);
      el.value = text;
      el.dispatchEvent(new w.Event('input', { bubbles: true }));
    },
  };
}
test('转人工复用工单并保留草稿，待接管禁止发言，接管后转义回复并归档', () => {
  const { w, d, data, click, input } = create();
  const c = data.chats[0];
  click('apply');
  assert.ok(c.draft);
  click('handoff');
  assert.equal(c.mode, 'wait');
  assert.equal(d.getElementById('draft'), null);
  const t = c.ticket;
  assert.equal(w.Desk.transition(c, 'handoff'), false);
  assert.equal(t, c.ticket);
  click('page:1');
  click('ticket:0');
  click('select:0');
  click('claim');
  assert.equal(c.mode, 'human');
  assert.equal(d.getElementById('draft').value, c.draft);
  input('draft', '<i>正在核实</i>');
  click('send');
  assert.equal(d.querySelectorAll('.bubble i').length, 0);
  assert.equal(c.messages.at(-1).text, '<i>正在核实</i>');
  click('end');
  click('finish');
  assert.equal(c.mode, 'closed');
  w.close();
});
test('筛选、忙碌拦截、审批拒绝校验、重复审批拒绝', () => {
  const { w, d, data, click, input } = create();
  input('search', '陈宇航');
  assert.equal(d.querySelectorAll('.session').length, 1);
  click('select:1');
  click('online');
  click('presence:off');
  click('claim');
  assert.equal(data.chats[1].mode, 'wait');
  click('page:2');
  click('approve:1');
  click('record:AP-1098:rejected');
  assert.ok(d.getElementById('rejectError'));
  input('comment', '缺材料');
  click('record:AP-1098:rejected');
  assert.equal(data.approvals[0].status, 'rejected');
  assert.equal(w.Desk.decide('AP-1098', 2, 'approved', ''), false);
  w.close();
});
test('六个导航入口与侧边栏、知识引用、内部备注、设计令牌', () => {
  const { w, d, data, click, input } = create();
  click('detail');
  assert.ok(d.getElementById('app').classList.contains('details'));
  click('side:1');
  click('detail');
  click('page:3');
  input('kb', '催单');
  click('use:0');
  assert.ok(data.chats[0].draft);
  click('note');
  input('noteText', '仅内部');
  click('saveNote');
  assert.equal(data.chats[0].note, '仅内部');
  click('page:4');
  assert.equal(d.querySelectorAll('.palette button').length, 10);
  click('page:5');
  click('quick');
  assert.equal(data.quick, true);
  click('page:0');
  click('back');
  assert.equal(d.getElementById('app').classList.contains('room'), false);
  w.close();
});
test('网络错误不产生本地成功，主动转接只传任务引用、原因和版本', async () => {
  const { w, data } = create();
  const c = data.chats[0];
  w.fetch = async (url, req) => {
    assert.equal(url, `/api/conversations/${c.id}/handoff`);
    assert.equal(req.headers['Idempotency-Key'], 'testkey');
    assert.deepEqual(Object.keys(JSON.parse(req.body)).sort(), ['reason', 'task_id', 'version']);
    return { ok: false, status: 409 };
  };
  await assert.rejects(w.Desk.apiClient(async () => 'demo').handoff(c, 'testkey'), { status: 409 });
  assert.equal(c.mode, 'ai');
  w.close();
});
