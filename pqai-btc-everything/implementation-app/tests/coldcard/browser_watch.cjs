/* Optional actual Chrome smoke: NODE_PATH points to a pinned Playwright install. */
const {chromium} = require('playwright');
const {spawn} = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const assert = require('node:assert/strict');
(async () => {
  const root = path.resolve(__dirname, '../..');
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'pqsb-watch-browser-'));
  const python = process.env.PQSB_PYTHON || 'python3';
  const server = spawn(python, ['-u', 'tools/pqsb_app.py', '--watch-only', '--no-browser', '--watch-db', path.join(temp,'public.sqlite'), '--core-regtest-url','http://127.0.0.1:1','--core-regtest-cookie',path.join(temp,'missing.cookie')], {cwd:root});
  let browser;
  let logs = '';
  server.stderr.on('data', b => {logs += b.toString();});
  try {
    const url = await new Promise((resolve,reject) => {
      const timer=setTimeout(()=>reject(new Error('server startup timeout: '+logs)),15000);
      server.stdout.on('data', b=>{logs+=b.toString();const match=logs.match(/http:\/\/127\.0\.0\.1:\d+\/\?t=[A-Za-z0-9_-]+/);if(match){clearTimeout(timer);resolve(match[0]);}});
      server.on('exit', code=>{clearTimeout(timer);reject(new Error('server exited '+code+': '+logs));});
    });
    browser = await chromium.launch({headless:true, executablePath:process.env.CHROME_BIN || (process.platform === 'darwin' ? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' : undefined)});
    const page = await browser.newPage({viewport:{width:1280,height:900}});
    const errors=[]; page.on('pageerror', e=>errors.push(e.message));
    await page.goto(url);
    await page.getByRole('heading',{name:'Connect your public wallet'}).waitFor();
    const batches=JSON.parse(await fs.readFile(path.join(__dirname,'public-v1-vectors.json'),'utf8'));
    const batch=batches.find(b=>b.network==='regtest' && b.construction==='segwit-pins' && b.profile===64);
    const file=path.join(temp,'batch.json'); await fs.writeFile(file,JSON.stringify(batch));
    await page.locator('#setup-connect').click();
    await page.locator('#label').fill('My public Q');
    await page.locator('#import-file').setInputFiles(file);
    await page.getByRole('button',{name:'Import public batch',exact:true}).click();
    await page.getByRole('heading',{name:'My public Q',exact:true}).waitFor();
    assert((await page.locator('#profile').innerText()).includes('segwit-pins'));
    assert((await page.locator('#discovery-coverage').textContent()).includes('Public metadata grants no authority'));
    await page.waitForFunction(()=>document.getElementById('wallets').textContent.includes('seed-only public discovery'));
    // Failed wallet switch must not leave old-wallet controls targeting another ID.
    const other=batches.find(b=>b.network==='main' && b.construction==='segwit-pins' && b.profile===64);
    await page.evaluate(async other=>{await api('/api/watch/import',{batch:JSON.stringify(other),label:'Other main wallet'});await refreshList();},other);
    await page.route('**/api/watch/wallet', async route=>{
      const request=route.request().postDataJSON();
      if(request.wallet_id===other.wallet_id) await route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:'injected switch failure'})});
      else await route.continue();
    });
    await page.getByRole('button',{name:'Other main wallet',exact:false}).click();
    await page.waitForFunction(()=>document.getElementById('notice').textContent.includes('injected switch failure'));
    assert(await page.locator('#detail').isHidden());
    assert(await page.getByRole('button',{name:'Allocate fresh receive vault',includeHidden:true}).isDisabled());
    await page.unroute('**/api/watch/wallet');
    await page.getByRole('button',{name:'My public Q',exact:false}).click();
    await page.getByRole('heading',{name:'My public Q',exact:true}).waitFor();
    await page.getByRole('button',{name:'Allocate fresh receive vault'}).click();
    await page.waitForFunction(()=>document.getElementById('received').textContent.includes('bcrt1'));
    const address=await page.locator('#received').innerText();
    assert(address.includes('Receive vault 0'));
    await page.getByRole('button',{name:'Refresh / continue scan'}).click();
    await page.waitForFunction(()=>document.getElementById('chain-status').textContent.includes('unavailable'));
    // A valid JSON backup at the restore byte limit must download unchanged.
    const canonical=await page.evaluate(async()=>{const r=await fetch('/api/watch/backup',{headers:{'X-Token':token}});return r.text();});
    const nearLimit=canonical+' '.repeat(33554432-Buffer.byteLength(canonical));
    await page.route('**/api/watch/backup',route=>route.fulfill({status:200,contentType:'application/json',body:nearLimit}));
    const downloadPromise=page.waitForEvent('download');
    await page.getByRole('button',{name:'Back up public wallets'}).click();
    const download=await downloadPromise; const backup=path.join(temp,'backup.json'); await download.saveAs(backup);
    const downloaded=await fs.readFile(backup,'utf8');
    assert.equal(downloaded,nearLimit);
    await page.unroute('**/api/watch/backup');
    const exported=JSON.parse(downloaded);
    assert.equal(exported.format,'pqsb-watch-backup');
    assert(!JSON.stringify(exported).includes('missing.cookie'));
    await page.locator('#add-wallet').click(); await page.locator('#setup-restore').click();
    await page.locator('#restore-file').setInputFiles(backup);
    await page.getByRole('button',{name:'Restore with allocation quarantine'}).click();
    await page.locator('#recovery').waitFor({state:'visible'});
    assert(await page.getByRole('button',{name:'Allocate fresh receive vault'}).isDisabled());
    await page.reload(); await page.getByRole('button',{name:'My public Q',exact:false}).click(); await page.getByRole('heading',{name:'My public Q',exact:true}).waitFor();
    assert(await page.getByRole('button',{name:'Allocate fresh receive vault'}).isDisabled());
    await page.setViewportSize({width:390,height:844});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
    if(process.env.WATCH_SCREENSHOT) await page.screenshot({path:process.env.WATCH_SCREENSHOT,fullPage:true});
    assert.deepEqual(errors,[]);
    console.log('PASS: real headless Chrome import/allocation, offline scan, public backup/restore, persistence and mobile layout');
  } finally {
    if(browser) await browser.close();
    server.kill('SIGTERM');
    await new Promise(resolve=>{if(server.exitCode!==null) resolve(); else server.once('exit',resolve);});
    await fs.rm(temp,{recursive:true,force:true});
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
