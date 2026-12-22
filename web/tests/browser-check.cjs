const { chromium } = require('playwright-core');
const path = require('node:path'), fs = require('node:fs'), assert = require('node:assert/strict');
const { pathToFileURL } = require('node:url');
const executablePath = process.env.BROWSER_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const outDir = path.resolve(__dirname, '../../output/ui-materials/qa');
(async () => {
  const browser = await chromium.launch({ executablePath, headless: true });
  const errors = [], results = [];
  try {
    const context = await browser.newContext({viewport:{width:1440,height:900},deviceScaleFactor:1});
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    page.on('requestfailed', req => errors.push(`network: ${req.url()}`));
    await page.goto(pathToFileURL(path.resolve(__dirname,'../yunqiao.html')).href);
    await page.waitForFunction(() => document.querySelectorAll('.session').length === 7);
    const metrics = async () => page.evaluate(() => ({vw:innerWidth,docW:document.documentElement.scrollWidth,boxes:Array.from(document.querySelectorAll('#app button, #app input, #app textarea')).filter(e=>e.offsetParent!==null&&!e.closest('.scroll')&&!e.closest('dialog')).map(e=>{const r=e.getBoundingClientRect();return {el:e.getAttribute('data-do')||e.id||e.getAttribute('aria-label'),r:{x:r.x,y:r.y,right:r.right,bottom:r.bottom,w:r.width,h:r.height}}}).filter(e=>e.r.right>innerWidth+1||e.r.x<0||e.r.bottom>innerHeight+1)}));
    const log = async (label, fn) => {await fn();results.push(label)};
    await log('初始桌面布局', async () => {const m=await metrics();assert.equal(m.docW,m.vw);assert.equal(m.boxes.length,0,JSON.stringify(m.boxes));});
    await page.screenshot({path:path.join(outDir,'desktop.png'),fullPage:true});
    const handoff = page.locator('[data-do="handoff"]');
    await log('建议回复和转人工',async()=>{await page.locator('[data-do="apply"]').click();assert.ok((await page.locator('#draft').inputValue()).length>0);await handoff.click();assert.ok(await page.locator('.chat-head .tag',{hasText:'待接管'}).isVisible());assert.equal(await page.locator('#draft').count(),0);assert.equal(await handoff.count(),0)});
    await page.screenshot({path:path.join(outDir,'waiting.png'),fullPage:true});
    await page.locator('[data-do="claim"]').click();
    await log('接管恢复草稿并发送',async()=>{assert.equal(await page.locator('#draft').inputValue(),'理解您出差前着急收货的心情。我可以为您转接人工客服，协助联系快递核实派送进度。');await page.locator('#draft').fill('您好，陈知夏已为您接管会话。');await page.locator('[data-do="send"]').click();assert.ok((await page.locator('.msg.out .bubble').allTextContents()).includes('您好，陈知夏已为您接管会话。'))});
    await page.screenshot({path:path.join(outDir,'claimed.png'),fullPage:true});
    await page.reload();await page.waitForSelector('#draft');
    await log('刷新保留会话和草稿',async()=>{assert.equal(await page.locator('#draft').inputValue(),'');assert.ok((await page.locator('.msg.out .bubble').allTextContents()).includes('您好，陈知夏已为您接管会话。'))});
    for (const [index,label] of ['接待工作台','工单','审批','知识库','规范','设置'].entries()) {
      await log(`打开「${label}」`,async()=>{await page.locator(`.rail [data-do="page:${index}"]`).click();const m=await metrics();assert.equal(m.docW,m.vw);assert.equal(m.boxes.length,0,JSON.stringify(m.boxes));});
      if(index===4)await page.screenshot({path:path.join(outDir,'design-system.png'),fullPage:true});
    }
await page.evaluate(() => { Desk.reset(); page=0; tableFilter='all'; enter(0); });await page.waitForSelector('.session',{state:'attached'});
      await log('审批通过和拒绝校验',async()=>{await page.locator('.rail [data-do="page:2"]').click();await page.locator('[data-do="approve:1"]').click();await page.locator('[data-do="record:AP-1098:rejected"]').click();assert.ok(await page.locator('#rejectError').isVisible());await page.locator('#comment').fill('请补充材料');await page.locator('[data-do="record:AP-1098:rejected"]').click();assert.equal(await page.locator('#modal').evaluate(e=>e.open),false);await page.locator('#records tbody tr',{hasText:'AP-1098'}).getByText('已拒绝').waitFor();});
    for (const [name,width,height] of [['laptop',1120,768],['tablet',820,900],['mobile',390,844],['small-mobile',360,780]]) {
      await page.setViewportSize({width,height});
      await page.goto(pathToFileURL(path.resolve(__dirname,'../yunqiao.html')).href);await page.waitForSelector('.session',{state:'attached'});await page.evaluate(()=>{try{sessionStorage.clear()}catch{};Desk.reset();page=0;query='';filter='all';enter(0);window.scrollTo(0,0);});
      await log(`${name} 主界面`,async()=>{const m=await metrics();assert.equal(m.docW,m.vw);assert.equal(m.boxes.length,0,JSON.stringify(m.boxes));await page.screenshot({path:path.join(outDir,`${name}-workspace.png`)});});
      await log(`${name} 转人工与侧栏`,async()=>{await page.locator('[data-do="back"]').evaluate(el=>{if(el.offsetParent!==null)el.click()});await page.locator('.session',{hasText:'橘子汽水'}).click();let b=page.locator('#dialogue [data-do="handoff"]');if(!await b.isVisible()){await page.locator('#dialogue [data-do="claim"]').waitFor();b=null;}if(b){const r=await b.boundingBox();assert.ok(r.x>=0&&r.x+r.width<=width+0.5);await b.click();await page.locator('#dialogue [data-do="claim"]').waitFor();}await page.locator('#dialogue [data-do="claim"]').click();await page.locator('#dialogue [data-do="end"]').waitFor();if(width<=760){await page.locator('[data-do="back"]').click();assert.equal(await page.evaluate(()=>document.querySelector('.rail').getBoundingClientRect().height<90),true)}const m=await metrics();assert.equal(m.docW,m.vw);assert.equal(m.boxes.length,0,JSON.stringify(m.boxes));});
      if(await page.locator('#dialogue [data-do="end"]').isVisible()){await page.locator('#dialogue [data-do="end"]').click();await page.locator('[data-do="finish"]').click();await page.locator('.chat-head .tag',{hasText:'已结束'}).waitFor();}
      await page.screenshot({path:path.join(outDir,`${name}-handoff.png`)});
      const backButton = page.locator('#dialogue [data-do="back"]');if(await backButton.isVisible()){await backButton.click();await page.locator('.session',{hasText:'橘子汽水'}).waitFor();}
    }
    if (errors.length) throw new Error(JSON.stringify(errors));
    console.log(JSON.stringify({passed: results.length, results, errors}, null, 2));
  } finally { await browser.close(); }
})().catch(err => {console.error(err.message);process.exitCode=1});
