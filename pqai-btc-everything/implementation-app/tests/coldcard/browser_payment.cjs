/* Actual app/UI + real consensus; explicitly synthetic public Core observations.
 * Requires PQSB_CONSENSUS_VERIFIER. No private wallet, real camera, mining/broadcast.
 */
const {chromium}=require('playwright');
const {spawn}=require('node:child_process');
const fs=require('node:fs/promises'),path=require('node:path'),os=require('node:os');
const assert=require('node:assert/strict');
(async()=>{
 const root=path.resolve(__dirname,'../..'),temp=await fs.mkdtemp(path.join(os.tmpdir(),'pqsb-browser-payment-'));
 const verifier=process.env.PQSB_CONSENSUS_VERIFIER;
 if(!verifier)throw Error('Set PQSB_CONSENSUS_VERIFIER to the real pinned qsb_verify executable');
 const cases=JSON.parse(await fs.readFile(path.join(__dirname,'device-payment-v1.json'),'utf8')).cases;
 const seg=cases.find(c=>c.batch.construction==='segwit-pins'),legacy=cases.find(c=>c.batch.construction==='legacy');
 const publicCases=JSON.parse(await fs.readFile(path.join(__dirname,'public-v1-vectors.json'),'utf8'));
 const importBatch=publicCases.find(c=>c.network==='main'&&c.construction==='segwit-pins'&&c.profile===64);
 const freshLegacy=publicCases.find(c=>c.network==='regtest'&&c.construction==='legacy'&&c.profile===100);
 let server,browser,info;const logs=[],errors=[];
 async function startServer(dbName='watch.sqlite'){
  server=spawn(process.env.PQSB_PYTHON||'python3',['-u',path.join(__dirname,'browser_payment_server.py'),'--db',path.join(temp,dbName),'--verifier',path.resolve(verifier)],{cwd:root});
  server.stderr.on('data',b=>logs.push(b.toString()));
  info=await new Promise((resolve,reject)=>{
   let data='';const timer=setTimeout(()=>reject(Error('Fixture server timeout '+logs.join(''))),15000);
   server.stdout.on('data',b=>{data+=b.toString();if(data.includes('\n')){clearTimeout(timer);try{resolve(JSON.parse(data.split('\n')[0]));}catch(e){reject(e);}}});
   server.once('exit',code=>{clearTimeout(timer);reject(Error('Fixture server exited '+code+' '+logs.join('')));});
  });
 }
 async function stopServer(){if(server&&server.exitCode===null){const child=server;await new Promise(resolve=>{child.once('exit',resolve);child.kill('SIGTERM');});}server=null;}
 const launch={headless:true,executablePath:process.env.CHROME_BIN||(process.platform==='darwin'?'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome':undefined)};
 async function open(video){
  browser=await chromium.launch({...launch,args:video?['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream',`--use-file-for-fake-video-capture=${video}`]:[]});
  const page=await browser.newPage({viewport:{width:1280,height:1000}});
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>{
   window.testStreams=[];
   if(navigator.mediaDevices){const original=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia=async opts=>{const stream=await original(opts);window.testStreams.push(stream);return stream;};}
  });
  await page.goto(info.url);await page.locator('#wallet-name').waitFor();return page;
 }
 async function select(page,name){await page.locator('#wallets button').filter({hasText:name}).click();await page.waitForFunction(name=>document.getElementById('wallet-name').textContent===name,name);}
 async function request(page){await page.locator('#requests button').first().click();await page.locator('#request-detail').waitFor();}
 async function prepare(page,caseValue){
  await select(page,info.labels[caseValue.batch.construction]);
  await page.locator('#recipient').fill(info.recipient);await page.locator('#amount').fill('89000');await page.locator('#fee').fill('1000');await page.locator('#with-change').check();
  await page.locator('#prepare-payment').click();
  await page.waitForFunction(()=>document.getElementById('request-state').textContent.startsWith('prepared'),null,{timeout:15000});
 }
 async function download(page,id,expected){
  const pending=page.waitForEvent('download');await page.locator('#'+id).click();const item=await pending;const target=path.join(temp,id+'-'+Date.now());await item.saveAs(target);assert.equal((await fs.readFile(target)).toString('hex'),expected);
 }
 async function qrVideo(page,bytesHex,type,file){
  const frames=await page.evaluate(async({bytesHex,type})=>{
   const {encodeBBQr}=await import('/transport.js');const {drawQR}=await import('/vendor/transport-primitives.js');
   const bytes=Uint8Array.from(bytesHex.match(/../g),x=>parseInt(x,16));const encoded=encodeBBQr(bytes,type,{version:20});
   const canvas=document.createElement('canvas'),full=document.createElement('canvas');full.width=640;full.height=480;const ctx=full.getContext('2d');const result=[];
   for(const frame of encoded.frames){await drawQR(canvas,frame,encoded.version);ctx.fillStyle='white';ctx.fillRect(0,0,640,480);ctx.drawImage(canvas,(640-canvas.width)/2,(480-canvas.height)/2);
    const rgba=ctx.getImageData(0,0,640,480).data;result.push(Array.from({length:640*480},(_,i)=>rgba[i*4]<128?16:235));}
   return result;
  },{bytesHex,type});
  const h=await fs.open(file,'w');await h.write('YUV4MPEG2 W640 H480 F10:1 Ip A1:1 C420jpeg\n');const uv=Buffer.alloc(640*480/2,128);
  for(const y of frames)for(let repeat=0;repeat<5;repeat++){await h.write('FRAME\n');await h.write(Buffer.from(y));await h.write(uv);}await h.close();
 }
 async function tracksEnded(page){await page.waitForFunction(()=>window.testStreams.length>0&&window.testStreams.every(s=>s.getTracks().every(t=>t.readyState==='ended')));assert(await page.locator('#camera-panel').isHidden());}
 try{
  await startServer();let page=await open();
  const publicVideo=path.join(temp,'public.y4m'),signedVideo=path.join(temp,'signed.y4m');
  await qrVideo(page,Buffer.from(JSON.stringify(importBatch)).toString('hex'),'J',publicVideo);
  await qrVideo(page,seg.signed_psbt,'P',signedVideo);
  await prepare(page,seg);
  // Decode the UI's actual animated canvas, not exported frame strings/API bytes.
  await page.locator('#request-qr').click();await page.locator('#qr-display canvas').waitFor();
  const decoded=await page.evaluate(async()=>{
   const {BBQrCollector}=await import('/transport.js');const {default:QrScanner}=await import('/vendor/qr-scanner.min.js');const {createWorker}=await import('/vendor/qr-scanner-worker.min.js');
   const worker=createWorker(),collector=new BBQrCollector(['P']),until=Date.now()+45000;
   try{while(Date.now()<until){const canvas=document.querySelector('#qr-display canvas');const decoded=await QrScanner.scanImage(canvas,{qrEngine:worker,returnDetailedScanResult:true});const result=collector.add(decoded.data);
    if(result.complete)return Array.from(result.bytes,b=>b.toString(16).padStart(2,'0')).join('');await new Promise(r=>setTimeout(r,45));}
    throw Error('Displayed unsigned BBQr did not complete');
   }finally{worker.terminate();}
  });
  assert.equal(decoded,seg.original);
  await download(page,'request-download',seg.original);
  // An observed deposit permanently removes the existing Legacy funding target.
  await select(page,info.labels.legacy);
  assert.equal(await page.locator('#funding-vault option').count(),0);
  assert(await page.locator('#prepare-funding').isDisabled());
  // File I/O must not turn later wallet/form edits into the original funding intent.
  // Use a distinct imported unused target; never try to fund the observed vault again.
  await select(page,info.labels['fresh-legacy']);
  assert.equal(await page.locator('#funding-vault option').count(),1);
  assert(await page.locator('#prepare-funding').isEnabled());
  await page.locator('#funding-amount').fill('100000');await page.locator('#funding-fee').fill('1000');await page.locator('#funding-change').fill(info.recipient);
  await page.locator('#funding-template').setInputFiles({name:'delayed-template.psbt',mimeType:'application/octet-stream',buffer:Buffer.from('70736274ff','hex')});
  await page.evaluate(()=>{
   window.originalArrayBuffer=File.prototype.arrayBuffer;window.fundingReadStarted=false;
   let release;const gate=new Promise(r=>release=r);window.releaseFundingRead=release;
   File.prototype.arrayBuffer=function(){const file=this;if(file.name!=='delayed-template.psbt')return window.originalArrayBuffer.call(file);
    window.fundingReadStarted=true;return gate.then(()=>window.originalArrayBuffer.call(file));};
  });
  await page.route('**/api/watch/funding/prepare',route=>route.fulfill({status:400,contentType:'application/json',body:JSON.stringify({error:'Synthetic intent capture only; no funding committed'})}));
  const captured=page.waitForRequest(r=>r.url().endsWith('/api/watch/funding/prepare')&&r.method()==='POST');
  await page.locator('#prepare-funding').click();await page.waitForFunction(()=>window.fundingReadStarted);
  await page.locator('#funding-amount').fill('1');await page.locator('#funding-fee').fill('2');await page.locator('#funding-change').fill('edited-after-click');
  await page.locator('#funding-template').setInputFiles({name:'replacement.psbt',mimeType:'application/octet-stream',buffer:Buffer.from('00','hex')});
  await select(page,info.labels['segwit-pins']);await page.evaluate(()=>window.releaseFundingRead());
  const intent=(await captured).postDataJSON();assert.equal(intent.wallet_id,freshLegacy.wallet_id);assert.equal(intent.amount,100000);assert.equal(intent.fee,1000);assert.equal(intent.external_change_address,info.recipient);assert.equal(intent.template_hex,'70736274ff');
  await page.waitForFunction(()=>document.getElementById('prepare-funding').dataset.busy!=='1');
  await page.unroute('**/api/watch/funding/prepare');await page.evaluate(()=>File.prototype.arrayBuffer=window.originalArrayBuffer);
  await browser.close();browser=null;
  // Public-wallet J import through actual fake-video camera capture.
  page=await open(publicVideo);await page.locator('#add-wallet').click();await page.locator('#setup-connect').click();await page.locator('#label').fill('Camera imported public wallet');await page.locator('#import-qr').click();
  await page.waitForFunction(()=>document.getElementById('wallet-name').textContent==='Camera imported public wallet',null,{timeout:60000});await tracksEnded(page);
  await browser.close();browser=null;
  // Restart both backend and browser: prepared request must remain exactly bound.
  await stopServer();await startServer();page=await open(signedVideo);
  await select(page,info.labels['segwit-pins']);await request(page);
  assert((await page.locator('#request-state').innerText()).includes('awaiting-signature'));
  await download(page,'request-download',seg.original);
  // Switching wallets/cancelling while a multi-frame camera scan is live stops tracks.
  await page.locator('#request-scan').click();await page.waitForFunction(()=>window.testStreams.some(s=>s.getTracks().some(t=>t.readyState==='live')));
  await select(page,info.labels.legacy);await tracksEnded(page);
  await select(page,info.labels['segwit-pins']);await request(page);await page.locator('#request-scan').click();
  await page.waitForFunction(()=>window.testStreams.some(s=>s.getTracks().some(t=>t.readyState==='live')));await page.locator('#camera-cancel').click();await tracksEnded(page);
  assert(!(await page.locator('#request-state').innerText()).includes('consensus verified'));
  await page.locator('#request-scan').click();
  await page.waitForFunction(()=>document.getElementById('request-state').textContent.includes('consensus verified'),null,{timeout:60000});await tracksEnded(page);
  await download(page,'result-psbt',seg.signed_psbt);await download(page,'result-tx',seg.raw);
  // Legacy P and T file fallback uses the same real verifier and frozen request.
  await prepare(page,legacy);await download(page,'request-download',legacy.original);
  for(const [name,hex] of [['legacy.psbt',legacy.signed_psbt],['legacy.txn',legacy.raw]]){
   const file=path.join(temp,name);await fs.writeFile(file,Buffer.from(hex,'hex'));await page.locator('#signed-file').setInputFiles(file);
   const returned=page.waitForResponse(r=>r.url().endsWith('/api/watch/request/result')&&r.request().method()==='POST');
   await page.locator('#request-upload').click();const response=await returned;assert.equal(response.status(),200,await response.text());assert((await response.json()).verified);
   await page.waitForFunction(()=>document.getElementById('request-state').textContent.includes('consensus verified'));
   await page.waitForFunction(()=>document.getElementById('request-upload').dataset.busy!=='1');
  }
  await download(page,'result-tx',legacy.raw);assert(await page.locator('#request-broadcast').isDisabled());
  await browser.close();browser=null;await stopServer();await startServer();page=await open();
  for(const caseValue of [seg,legacy]){await select(page,info.labels[caseValue.batch.construction]);await request(page);assert((await page.locator('#request-state').innerText()).includes('consensus verified'));await download(page,'result-tx',caseValue.raw);}
  // Restore into a genuinely fresh database: cached verification is not trusted.
  const backupDownload=page.waitForEvent('download');await page.locator('#backup').click();const backupFile=path.join(temp,'public-backup.json');await (await backupDownload).saveAs(backupFile);
  await browser.close();browser=null;await stopServer();await startServer('restored.sqlite');page=await open();
  await page.locator('#add-wallet').click();await page.locator('#setup-restore').click();await page.locator('#restore-file').setInputFiles(backupFile);await page.locator('#restore').click();
  await page.waitForFunction(()=>document.getElementById('notice').textContent.includes('restored with allocation quarantine'));
  for(const caseValue of [seg,legacy]){
   await select(page,info.labels[caseValue.batch.construction]);await request(page);
   assert(await page.locator('#result-tx').isDisabled());assert(await page.locator('#request-reverify').isEnabled());
   const verified=page.waitForResponse(r=>r.url().endsWith('/api/watch/request/reverify')&&r.request().method()==='POST');
   await page.locator('#request-reverify').click();const response=await verified;assert.equal(response.status(),200,await response.text());assert((await response.json()).verified);
   await page.waitForFunction(()=>document.getElementById('request-state').textContent.includes('consensus verified'));
   await download(page,'result-tx',caseValue.raw);assert(await page.locator('#prepare-payment').isDisabled());
  }
  assert.deepEqual(errors,[]);assert(!logs.some(x=>x.includes('Traceback')));
  console.log('PASS integrated real UI: unsigned QR pixels, public J camera import, signed P camera verification, switch/cancel cleanup, Legacy P/T file fallback, backend/browser restart persistence, unused-target delayed-file intent snapshot, funded Legacy target exclusion, restored-result reverify UI; real consensus, synthetic Core only');
 }finally{if(browser)await browser.close();await stopServer();await fs.rm(temp,{recursive:true,force:true});}
})().catch(error=>{console.error(error);process.exitCode=1;});
