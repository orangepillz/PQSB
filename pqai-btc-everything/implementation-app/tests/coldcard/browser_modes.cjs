/* Integrated local app: same chrome, distinct storage and API capabilities. */
const {chromium}=require('playwright'),{spawn}=require('node:child_process');
const fs=require('node:fs/promises'),path=require('node:path'),os=require('node:os'),assert=require('node:assert/strict');
(async()=>{
 const root=path.resolve(__dirname,'../..'),temp=await fs.mkdtemp(path.join(os.tmpdir(),'pqsb-modes-'));
 // Keep the ordinary software wallet/config away from the operator's files.
 const setup=`import importlib.util,sys; from pathlib import Path; p=Path(sys.argv.pop(1)); s=importlib.util.spec_from_file_location('app','tools/pqsb_app.py'); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); m.STATE.update(home=str(p/'software'),folder=str(p/'software'/'vault-01')); m.SETTINGS=str(p/'settings.json'); m.main()`;
 const server=spawn(process.env.PQSB_PYTHON||'python3',['-u','-c',setup,temp,'--watch-only','--no-browser','--watch-db',path.join(temp,'watch.sqlite')],{cwd:root});
 let logs='',browser;server.stderr.on('data',b=>logs+=b);const errors=[];
 try{
  const url=await new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(Error(logs)),15000);server.stdout.on('data',b=>{logs+=b;const m=logs.match(/http:\/\/127\.0\.0\.1:\d+\/\?t=[A-Za-z0-9_-]+/);if(m){clearTimeout(timer);resolve(m[0]);}});server.on('exit',code=>{clearTimeout(timer);reject(Error('server '+code+' '+logs));});});
  browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_BIN||(process.platform==='darwin'?'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome':undefined)});
  const page=await browser.newPage({viewport:{width:1440,height:1000}});page.on('pageerror',e=>errors.push(e.message));
  await page.goto(url);await page.getByRole('heading',{name:'Connect your public wallet'}).waitFor();
  assert(!/\b(COLDCARD|Coldcard|Q)\b/.test(await page.locator('body').innerText()));
  const hardwareURL=await page.getByRole('link',{name:'Hardware wallet',exact:true}).getAttribute('href');
  const hardwareToken=new URL(url).searchParams.get('t');
  const batch=JSON.parse(await fs.readFile(path.join(__dirname,'public-v2-vectors.json'))).find(b=>b.network==='regtest'&&b.construction==='segwit-pins'&&b.profile===64);
  await page.locator('#label').fill('My hardware wallet');
  await page.locator('#import-file').setInputFiles({name:'public.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(batch))});
  await page.locator('#import').click();await page.getByRole('heading',{name:'My hardware wallet',exact:true}).waitFor();
  const visual=()=>page.evaluate(()=>({font:getComputedStyle(document.body).fontFamily,background:getComputedStyle(document.body).backgroundColor,h1:getComputedStyle(document.querySelector('h1')).fontSize}));
  const hardwareStyle=await visual();
  await page.getByRole('link',{name:'Software wallet',exact:true}).click();
  await page.getByRole('heading',{name:'Vaults',exact:true}).waitFor();
  assert.deepEqual(await visual(),hardwareStyle);
  assert((await page.locator('.caution').innerText()).includes('plaintext on this computer'));
  assert(!(await page.locator('#vlist').innerText()).includes('My hardware wallet'));
  const softwareToken=new URL(page.url()).searchParams.get('t');
  assert.notEqual(softwareToken,hardwareToken);
  assert.equal((await page.request.get(new URL('/api/state',url).href,{headers:{'X-Token':hardwareToken}})).status(),403);
  assert.equal((await page.request.get(new URL('/api/watch/wallets',url).href,{headers:{'X-Token':softwareToken}})).status(),403);
  await page.getByRole('link',{name:'Hardware wallet',exact:true}).click();
  await page.getByRole('heading',{name:'My hardware wallet',exact:true}).waitFor();
  await page.reload();await page.getByRole('heading',{name:'My hardware wallet',exact:true}).waitFor();
  for(const colorScheme of ['light','dark']){
   await page.emulateMedia({colorScheme});
   for(const width of [1440,390]){
    await page.setViewportSize({width,height:1000});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`horizontal overflow ${colorScheme} ${width}`);
    if(process.env.MODES_SCREENSHOT_DIR){await fs.mkdir(process.env.MODES_SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.MODES_SCREENSHOT_DIR,`hardware-${colorScheme}-${width}.png`),fullPage:true});}
   }
  }
  await page.emulateMedia({colorScheme:'light'});await page.setViewportSize({width:1440,height:1000});
  await page.getByRole('link',{name:'Software wallet',exact:true}).click();await page.getByRole('heading',{name:'Vaults',exact:true}).waitFor();
  if(process.env.MODES_SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.MODES_SCREENSHOT_DIR,'software.png'),fullPage:true});
  assert.deepEqual(errors,[]);console.log('Mode navigation, shared styles, persistence, API isolation and responsive light/dark layouts passed');
 }finally{if(browser)await browser.close();server.kill('SIGTERM');await new Promise(resolve=>server.once('exit',resolve));}
})().catch(e=>{console.error(e);process.exitCode=1;});
