/* Real Chrome/public APIs; no fake signing, no chain-discovery claim. */
const {chromium}=require('playwright'),{spawn}=require('node:child_process');
const fs=require('node:fs/promises'),path=require('node:path'),os=require('node:os'),assert=require('node:assert/strict');
(async()=>{
 const root=path.resolve(__dirname,'../..'),temp=await fs.mkdtemp(path.join(os.tmpdir(),'pqsb-discovery-'));
 const server=spawn(process.env.PQSB_PYTHON||'python3',['-u','tools/pqsb_app.py','--watch-only','--no-browser','--watch-db',path.join(temp,'watch.sqlite')],{cwd:root});
 let logs='',browser;server.stderr.on('data',b=>logs+=b);const errors=[];
 try{
  const url=await new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(Error(logs)),15000);server.stdout.on('data',b=>{logs+=b;const m=logs.match(/http:\/\/127\.0\.0\.1:\d+\/\?t=[A-Za-z0-9_-]+/);if(m){clearTimeout(timer);resolve(m[0]);}});server.on('exit',code=>{clearTimeout(timer);reject(Error('server '+code+' '+logs));});});
  browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_BIN||(process.platform==='darwin'?'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome':undefined)});
  const page=await browser.newPage();page.on('pageerror',e=>errors.push(e.message));await page.goto(url);
  await page.locator('#setup-connect').click();await page.locator('#setup-discover').click();
  await page.locator('#discovery-plan').click();await page.waitForFunction(()=>document.querySelectorAll('#discovery-requests option').length===26);
  await page.locator('.discovery-range summary').click();
  await page.locator('#discovery-accounts').fill('8');await page.locator('#discovery-count').fill('16');await page.locator('#discovery-plan').click();
  await page.waitForFunction(()=>document.querySelectorAll('#discovery-requests option').length===208);
  const download=page.waitForEvent('download');await page.locator('#discovery-download').click();const file=path.join(temp,'request.json');await(await download).saveAs(file);
  const request=JSON.parse(await fs.readFile(file));assert.equal(request.format,'pqsb-discovery-request');assert.equal(request.count,16);assert.equal(request.account_index,'0');
  // Hold the request response, cancel, then release. Async completion must not
  // start rendering after cancellation (also covers cached module imports).
  let releaseQR,enteredQR;const qrArrived=new Promise(r=>enteredQR=r),qrHeld=new Promise(r=>releaseQR=r);
  await page.route('**/api/watch/discovery/request',async route=>{enteredQR();await qrHeld;await route.continue();});
  await page.locator('#discovery-qr').click();await qrArrived;
  await page.locator('#discovery-cancel').click();releaseQR();
  await page.waitForFunction(()=>!document.getElementById('discovery-qr').disabled);
  assert.equal(await page.locator('#discovery-display canvas').count(),0,'cancelled request started a QR renderer');
  await page.unroute('**/api/watch/discovery/request');
  await page.locator('#discovery-qr').click();await page.locator('#discovery-display canvas').waitFor();
  const decoded=await page.evaluate(async()=>{const {default:Scanner}=await import('/vendor/qr-scanner.min.js');const {createWorker}=await import('/vendor/qr-scanner-worker.min.js');const {BBQrCollector}=await import('/transport.js');const worker=createWorker();try{const frame=await Scanner.scanImage(document.querySelector('#discovery-display canvas'),{qrEngine:worker,returnDetailedScanResult:true});return JSON.parse(new TextDecoder().decode(new BBQrCollector(['J']).add(frame.data).bytes));}finally{worker.terminate();}});
  assert.deepEqual(decoded,request);await page.locator('#discovery-cancel').click();
  const fixtures=JSON.parse(await fs.readFile(path.join(__dirname,'public-v1-vectors.json')));
  const batch=fixtures.find(b=>b.network==='regtest'&&b.construction==='segwit-pins');
  const raw=JSON.stringify(batch)+'\n'+JSON.stringify(batch)+'\n';
  await page.locator('#discovery-file').setInputFiles({name:'q-export.ndjson',mimeType:'application/x-ndjson',buffer:Buffer.from(raw)});
  await page.locator('#discovery-import').click();await page.waitForFunction(()=>document.getElementById('discovery-progress').textContent.startsWith('Imported: 2'));
  assert(await page.locator('#receive').isDisabled());assert(await page.locator('#with-change').isDisabled());
  assert((await page.locator('#recovery').innerText()).includes('Discovery only'));
  const coverage=JSON.parse(await page.locator('#discovery-coverage').textContent());assert.deepEqual(coverage.ranges,{receive:[['0','0']],change:[]});assert.equal(coverage.generation,1);assert.equal(coverage.complete_history,false);
  // Reload/reimport retains the same public coordinates and never re-enables allocation.
  await page.reload();await page.locator('#wallet-name').waitFor();assert(await page.locator('#receive').isDisabled());
  assert((await page.locator('#profile').innerText()).includes('segwit-pins'));
  assert((await page.locator('#wallets').innerText()).includes('seed-only public discovery'));
  await page.locator('#add-wallet').click();await page.locator('#setup-connect').click();await page.locator('#setup-discover').click();
  let release,entered;const arrived=new Promise(r=>entered=r),held=new Promise(r=>release=r);
  await page.route('**/api/watch/discovery/import',async route=>{entered();await held;await route.continue();});
  await page.locator('#discovery-file').setInputFiles({name:'cancel.ndjson',mimeType:'application/x-ndjson',buffer:Buffer.from(raw)});
  await page.locator('#discovery-import').click();await arrived;await page.locator('#discovery-cancel').click();release();
  await page.waitForFunction(()=>document.getElementById('discovery-progress').textContent.startsWith('Cancelled: 1'));
  await page.unroute('**/api/watch/discovery/import');
  const third=fixtures.find(b=>b.network==='main'&&b.construction==='legacy');
  await page.locator('#discovery-file').setInputFiles({name:'partial.ndjson',mimeType:'application/x-ndjson',buffer:Buffer.from(JSON.stringify(third)+'\nnot-json\n')});
  await page.locator('#discovery-import').click();await page.waitForFunction(()=>document.querySelectorAll('#wallets button').length===2);
  assert(await page.locator('#receive').isDisabled());
  const allocated={...fixtures.find(b=>b.network==='main'&&b.construction==='segwit-pins'),purpose:'allocated'};
  await page.evaluate(async batch=>{const w=await api('/api/watch/import',{batch:JSON.stringify(batch),label:'New allocated Q wallet'});await choose(w.wallet_id);await refreshList();},allocated);
  assert(!(await page.locator('#receive').isDisabled()));assert(!(await page.locator('#with-change').isDisabled()));
  await page.getByRole('button',{name:'New allocated Q wallet',exact:false}).click();
  await page.locator('#receive').click();await page.waitForFunction(()=>document.getElementById('received').textContent.includes('bc1'));
  await page.evaluate(async batch=>{batch.purpose='discovery';const w=await api('/api/watch/import',{batch:JSON.stringify(batch),label:'New allocated Q wallet'});await choose(w.wallet_id);},allocated);
  assert(await page.locator('#receive').isDisabled());
  await page.evaluate(async batch=>{const w=await api('/api/watch/import',{batch:JSON.stringify(batch),label:'New allocated Q wallet'});await choose(w.wallet_id);},allocated);
  assert(await page.locator('#receive').isDisabled());assert.deepEqual(errors,[]);
  console.log('PASS Chrome discovery: bounded plan, actual J QR pixels, streaming duplicate import, exact coverage, quarantine, reload, partial failure retained; no signing/chain claim');
 }finally{if(browser)await browser.close();server.kill('SIGTERM');await fs.rm(temp,{recursive:true,force:true});}
})().catch(e=>{console.error(e);process.exitCode=1;});
