/* Real QR pixels + local worker + Chromium fake-video getUserMedia. No secrets. */
const {chromium}=require('playwright');
const fs=require('node:fs/promises'), path=require('node:path'), http=require('node:http');
const os=require('node:os'), assert=require('node:assert/strict'), zlib=require('node:zlib');
(async()=>{
 const assets=path.resolve(__dirname,'../../qsb2/coldcard/assets');
 const temp=await fs.mkdtemp(path.join(os.tmpdir(),'pqsb-bbqr-camera-'));
 let browser;
 const server=http.createServer(async(req,res)=>{
  try {
   const name=new URL(req.url,'http://localhost').pathname;
   let data,kind='text/javascript';
   if(name==='/'){data='<html><body><div id="qr"></div><video id="camera"></video></body></html>';kind='text/html';}
   else if(name==='/transport.js'||/^\/vendor\/[a-z0-9.-]+\.js$/.test(name))data=await fs.readFile(path.join(assets,name));
   else{res.writeHead(404);res.end();return;}
   res.setHeader('Content-Type',kind);res.setHeader('Content-Security-Policy',"default-src 'none'; script-src 'self'; worker-src 'self'; media-src 'self' blob:; img-src 'self' data:; style-src 'self'");res.end(data);
  }catch(error){res.writeHead(500);res.end(String(error));}
 });
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
 const url=`http://127.0.0.1:${server.address().port}`;
 const launch={headless:true,executablePath:process.env.CHROME_BIN||(process.platform==='darwin'?'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome':undefined)};
 async function pageReady(){const page=await browser.newPage();await page.goto(url);await page.evaluate(async()=>{window.t=await import('/transport.js');});return page;}
 try {
  browser=await chromium.launch(launch);
  const page=await pageReady(), errors=[];page.on('pageerror',e=>errors.push(e.message));
  const cases=JSON.parse(await fs.readFile(path.join(__dirname,'bbqr-vectors.json'),'utf8'));
  await page.evaluate(cases=>{
   const assert=(x,m)=>{if(!x)throw Error(m);};
   for(const c of cases){const collector=new t.BBQrCollector([c.type]);let result;
    for(const frame of [...c.frames].reverse()){result=collector.add(frame);assert(collector.add(frame).received===result.received,'duplicate progress');}
    assert(result.complete && [...result.bytes].map(x=>x.toString(16).padStart(2,'0')).join('')===c.hex,'cross-language bytes');
    for(const encoding of ['H','2','Z']){
     const encoded=t.encodeBBQr(result.bytes,c.type,{encoding,version:15});const collector2=new t.BBQrCollector([c.type]);let joined;
     for(const f of encoded.frames)joined=collector2.add(f);
     assert(joined.complete&&joined.bytes.every((v,i)=>v===result.bytes[i]),'JS roundtrip');
    }
   }
   const invalid=['','B$HP000041','B$HP010141','B$HP0!0041','B$HP01004g','B$HP010041 ','B$HP0100A','B$2P0100AB','B$2P0100MZ======','B$2P0100A','B$2X0100MY'];
   for(const frame of invalid){const c=new t.BBQrCollector();let rejected=false;try{c.add(frame);}catch{rejected=true;}assert(rejected,'malformed rejected');
    rejected=false;try{c.add('B$HP010041');}catch{rejected=true;}assert(rejected,'failed latch');c.reset();assert(c.add('B$HP010041').complete,'reset');}
   for(const frames of [['B$HP020041','B$HP020042'],['B$HP020041','B$HT020142'],['B$HP030041','B$HP03014243'],['B$HP02014142','B$HP020041'],['B$2P0200MY','B$2P0201MY']]){
    const c=new t.BBQrCollector();let rejected=false;try{for(const f of frames)c.add(f);}catch{rejected=true;}assert(rejected,'conflict rejected');
   }
  },cases);
  const malformed=[zlib.deflateRawSync(Buffer.alloc(512001,120),{windowBits:10}),Buffer.concat([zlib.deflateRawSync(Buffer.from('ok'),{windowBits:10}),Buffer.from('extra')]),zlib.deflateRawSync(Buffer.alloc(1000,120),{windowBits:10}).subarray(0,-1)];
  await page.evaluate(async raws=>{
   const {base32}=await import('/vendor/transport-primitives.js');
   for(const raw of raws){const text=base32.encode(Uint8Array.from(raw)).replace(/=+$/,'');const count=Math.ceil(text.length/512);const c=new t.BBQrCollector();let rejected=false;
    try{for(let i=0;i<count;i++)c.add('B$ZP'+count.toString(36).toUpperCase().padStart(2,'0')+i.toString(36).toUpperCase().padStart(2,'0')+text.slice(i*512,(i+1)*512));}catch{rejected=true;}
    if(!rejected)throw Error('compression malformed/bomb accepted');
   }
  },malformed.map(x=>[...x]));
  // Decode actual canvas pixels using the locally served fallback worker.
  const videoFrames=await page.evaluate(async()=>{
   const {drawQR}=await import('/vendor/transport-primitives.js');
   const {createWorker}=await import('/vendor/qr-scanner-worker.min.js');
   const {default:QrScanner}=await import('/vendor/qr-scanner.min.js');
   const payload=Uint8Array.from({length:700},(_,i)=>(i*53)%256);
   const encoded=t.encodeBBQr(payload,'P',{encoding:'H',version:10});
   const worker=createWorker();const frames=[];const canvas=document.createElement('canvas');
   try{for(const text of encoded.frames){await drawQR(canvas,text,10);const decoded=await QrScanner.scanImage(canvas,{qrEngine:worker,returnDetailedScanResult:true});
    if(decoded.data!==text)throw Error('rendered pixel decode differs');
    const full=document.createElement('canvas');full.width=640;full.height=480;const ctx=full.getContext('2d');ctx.fillStyle='white';ctx.fillRect(0,0,640,480);ctx.drawImage(canvas,(640-canvas.width)/2,(480-canvas.height)/2);
    const rgba=ctx.getImageData(0,0,640,480).data;frames.push(Array.from({length:640*480},(_,i)=>rgba[4*i]<128?16:235));
   }}finally{worker.terminate();}
   window.expectedPayload=Array.from(payload);
   return {frames,expected:Array.from(payload)};
  });
  await page.evaluate(async()=>{
   const control=t.showBBQr(document.getElementById('qr'),new Uint8Array(1000).fill(65),'J',{version:10,interval:100});
   await new Promise(r=>setTimeout(r,100));if(!document.querySelector('canvas'))throw Error('display missing');
   control.pause();control.resume();control.stop();await new Promise(r=>setTimeout(r,120));if(document.querySelector('#qr canvas'))throw Error('cancelled display remains');
  });
  assert.deepEqual(errors,[]);
  // Emit YUV420 frames made from the actual QR pixels; Chromium camera reads these.
  const file=path.join(temp,'bbqr.y4m'),handle=await fs.open(file,'w');
  await handle.write('YUV4MPEG2 W640 H480 F10:1 Ip A1:1 C420jpeg\n');
  const chroma=Buffer.alloc(640*480/2,128);
  for(const luma of videoFrames.frames)for(let n=0;n<12;n++){await handle.write('FRAME\n');await handle.write(Buffer.from(luma));await handle.write(chroma);}
  await handle.close();await browser.close();
  browser=await chromium.launch({...launch,args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream',`--use-file-for-fake-video-capture=${file}`]});
  const camera=await pageReady();
  const outcome=await camera.evaluate(async expected=>{
   const video=document.getElementById('camera');let streams=[];
   const get=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);window.actualGetUserMedia=get;
   navigator.mediaDevices.getUserMedia=async opts=>{const stream=await get(opts);streams.push(stream);return stream;};
   return await new Promise((resolve,reject)=>{
    const timeout=setTimeout(()=>{controller.stop();reject(Error('fake-video camera timeout'));},30000);
    const controller=t.startCamera(video,{types:['P'],onError:reject,onResult:result=>{
     clearTimeout(timeout);if(result.bytes.length!==expected.length||result.bytes.some((v,i)=>v!==expected[i]))return reject(Error('camera payload differs'));
     resolve({tracksStopped:streams.every(s=>s.getTracks().every(t=>t.readyState==='ended')),detached:video.srcObject===null});
    }});
    controller.ready.catch(reject);
   });
  },videoFrames.expected);
  assert(outcome.tracksStopped&&outcome.detached);
  // Wrong transport type and cancellation during an actual worker decode stop tracks.
  await camera.evaluate(async()=>{
   const video=document.getElementById('camera');let streams=[];
   navigator.mediaDevices.getUserMedia=async opts=>{const s=await window.actualGetUserMedia(opts);streams.push(s);return s;};
   await new Promise((resolve,reject)=>{
    const timeout=setTimeout(()=>reject(Error('wrong-type scan timeout')),15000);
    t.startCamera(video,{types:['J'],onResult:()=>reject(Error('wrong-type result')),onError:()=>{clearTimeout(timeout);resolve();}});
   });
   if(streams.some(s=>s.getTracks().some(t=>t.readyState!=='ended')))throw Error('error left camera tracks live');
   let callbacks=0;
   const controller=t.startCamera(video,{onResult:()=>callbacks++,onError:()=>callbacks++,onProgress:()=>callbacks++});
   await controller.ready;controller.stop();await new Promise(r=>setTimeout(r,300));
   if(callbacks || video.srcObject!==null || streams.some(s=>s.getTracks().some(t=>t.readyState!=='ended')))throw Error('in-flight decode cancellation leaked');
  });
  // Cancellation while permission is pending must stop a subsequently returned stream.
  await camera.evaluate(async()=>{
   const video=document.getElementById('camera');let deliver,stops=0,callbacks=0;
   navigator.mediaDevices.getUserMedia=()=>new Promise(r=>deliver=r);
   const controller=t.startCamera(video,{onResult:()=>callbacks++,onError:()=>callbacks++,onProgress:()=>callbacks++});
   controller.stop();deliver({getTracks:()=>[{stop:()=>stops++}]});await controller.ready;
   if(stops!==1||callbacks!==0||video.srcObject!==null)throw Error('pending permission cancellation leaked');
   navigator.mediaDevices.getUserMedia=async()=>{throw Error('permission denied');};let failure=0;
   const denied=t.startCamera(video,{onError:()=>failure++});try{await denied.ready;}catch{}
   if(failure!==1||video.srcObject!==null)throw Error('permission failure lifecycle');
  });
  console.log('PASS BBQr codec, malformed/bomb bounds, real rendered pixels/local worker, actual fake-video getUserMedia capture, display and cancellation');
 }finally{if(browser)await browser.close();await new Promise(r=>server.close(r));await fs.rm(temp,{recursive:true,force:true});}
})().catch(error=>{console.error(error);process.exitCode=1;});
