/* Real Chrome controls + public fixtures + explicit Core model, not real-chain evidence. */
const {chromium}=require('playwright'),{spawn}=require('node:child_process');
const fs=require('node:fs/promises'),path=require('node:path'),os=require('node:os'),assert=require('node:assert/strict');
(async()=>{
 const temp=await fs.mkdtemp(path.join(os.tmpdir(),'pqsb-bulk-browser-'));
 const server=spawn(process.env.PQSB_PYTHON||'python3',['-u',path.join(__dirname,'browser_bulk_server.py'),path.join(temp,'watch.sqlite')]);
 let logs='',browser;server.stderr.on('data',b=>logs+=b);
 try{
  const url=await new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(Error(logs)),15000);server.stdout.on('data',b=>{logs+=b;const m=logs.match(/http:\/\/127\.0\.0\.1:\d+\/\?t=[A-Za-z0-9_-]+/);if(m){clearTimeout(timer);resolve(m[0]);}});});
  browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_BIN||(process.platform==='darwin'?'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome':undefined)});
  const page=await browser.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));await page.goto(url);
  await page.waitForFunction(()=>document.getElementById('discovery-scan-progress').textContent.includes('idle'));
  await page.locator('#add-wallet').click();await page.locator('#setup-connect').click();await page.locator('#setup-discover').click();
  await page.locator('#discovery-scan').click();await page.waitForFunction(()=>document.getElementById('discovery-scan-progress').textContent.includes('scanning'));
  assert(await page.locator('#discovery-scan').isDisabled());
  await page.locator('#discovery-scan-cancel').click();
  await page.waitForFunction(()=>document.getElementById('discovery-scan-progress').textContent.includes('canceled'));
  await page.locator('#discovery-scan').click();
  await page.waitForFunction(()=>document.getElementById('discovery-scan-progress').textContent.includes('complete'),{},{timeout:30000});
  await page.waitForFunction(()=>document.getElementById('chain-status').textContent.includes('scanned 24 / 24'));
  assert.equal(await page.locator('#confirmed').textContent(),'0.00000000 BTC');
  assert((await page.locator('#discovery-coverage').textContent()).includes('"complete_history": true'));
  const state=await page.evaluate(()=>api('/api/watch/discovery/scan/status',{network:'regtest'}));
  assert.equal(state.total_wallets,2);assert(state.rounds>=3);assert.equal(state.running,false);
  const wallets=await page.evaluate(()=>api('/api/watch/wallets'));
  assert(wallets.wallets.every(w=>w.discovery.complete_history&&w.observation.scanned_height===24));
  await page.reload();await page.waitForFunction(()=>document.getElementById('discovery-scan-progress').textContent.includes('complete'));
  await page.locator('#add-wallet').click();await page.locator('#setup-connect').click();await page.locator('#setup-discover').click();
  await page.locator('#discovery-network').selectOption('main');
  await page.waitForFunction(()=>document.getElementById('discovery-scan-progress').textContent.startsWith('main: idle'));
  await page.locator('#discovery-scan').click();await page.waitForFunction(()=>document.getElementById('notice').textContent.includes('No local Core'));
  await page.setViewportSize({width:390,height:844});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  assert.deepEqual(errors,[]);console.log('PASS Chrome bulk recovery scan: one-click rounds, cancel/resume, all-wallet coverage, reload, network selection, mobile');
 }finally{if(browser)await browser.close();server.kill();await fs.rm(temp,{recursive:true,force:true});}
})().catch(error=>{console.error(error);process.exitCode=1;});
