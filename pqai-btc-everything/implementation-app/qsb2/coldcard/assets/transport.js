/* Public transport only. A decoded BBQr never authenticates a wallet or payment. */
import {splitQRs, base32, Inflate, drawQR} from './vendor/transport-primitives.js';
import QrScanner from './vendor/qr-scanner.min.js';
import {createWorker} from './vendor/qr-scanner-worker.min.js';

export const LIMITS = Object.freeze({P:[1024000,512000], T:[1024000,512000], J:[4194304,2097152]});
const FRAME_MAX=4296, PARTS_MAX=1295;
const activeCameras=new WeakMap();
const typeOkay = type => Object.hasOwn(LIMITS,type);
const integer = (n,lo,hi) => Number.isInteger(n) && n>=lo && n<=hi;
function decodePart(text,encoding) {
  if (encoding==='H') {
    if(text.length%2 || !/^[0-9A-F]+$/.test(text)) throw Error('Invalid uppercase hex chunk');
    return Uint8Array.from(text.match(/../g), x=>parseInt(x,16));
  }
  if(![0,2,4,5,7].includes(text.length%8) || !/^[A-Z2-7]+$/.test(text)) throw Error('Invalid unpadded base32 chunk');
  const bytes=base32.decode(text+'='.repeat((8-text.length%8)%8));
  if(base32.encode(bytes).replace(/=+$/,'')!==text) throw Error('Noncanonical base32 bits');
  return bytes;
}

export function encodeBBQr(bytes,type,{encoding='Z',version=15}={}) {
  if(!(bytes instanceof Uint8Array) || !bytes.length || !typeOkay(type)) throw Error('Expected nonempty public bytes and P/T/J type');
  if(bytes.length>LIMITS[type][1] || !['H','2','Z'].includes(encoding) || !integer(version,1,40)) throw Error('BBQr data/options outside limits');
  const result=splitQRs(bytes,type,{encoding,minVersion:version,maxVersion:version,minSplit:1,maxSplit:PARTS_MAX});
  const frames=result.parts;
  if(!frames.length || frames.length>PARTS_MAX || frames.reduce((n,f)=>n+f.length,0)>LIMITS[type][0]) throw Error('BBQr exceeds session limits; use a denser QR or file transfer');
  // Reference encoder is not our decoder security boundary. Check generated framing too.
  if(frames.some(f=>f.length>FRAME_MAX || !f.startsWith('B$'))) throw Error('Invalid generated BBQr framing');
  return {frames,version:result.version,encoding:result.encoding};
}

export class BBQrCollector {
  constructor(types=['P','T','J']) {
    this.types=new Set(types);
    if(!this.types.size || [...this.types].some(t=>!typeOkay(t))) throw Error('Unsupported expected BBQr types');
    this.reset();
  }
  reset() { this.header=null; this.parts=new Map(); this.encoded=0; this.chunkSize=null; this.result=null; this.failed=false; }
  add(frame) {
    if(this.failed) throw Error('BBQr session failed; reset required');
    try { return this._add(frame); }
    catch(error) { this.reset(); this.failed=true; throw error; }
  }
  _add(frame) {
    if(typeof frame!=='string' || frame.length<9 || frame.length>FRAME_MAX || !/^B\$[H2Z][PTJ][0-9A-Z]{4}[0-9A-Z]+$/.test(frame)) throw Error('Invalid BBQr frame');
    const encoding=frame[2],type=frame[3],total=parseInt(frame.slice(4,6),36),index=parseInt(frame.slice(6,8),36),data=frame.slice(8);
    if(!this.types.has(type) || !integer(total,1,PARTS_MAX) || index>=total) throw Error('Unexpected type or invalid frame index/count');
    if(this.header!==null && frame.slice(0,6)!==this.header) throw Error('Mixed BBQr session');
    this.header=frame.slice(0,6);
    decodePart(data,encoding);
    if(index<total-1) {
      if(data.length%(encoding==='H'?2:8)) throw Error('Nonfinal chunk alignment');
      if(this.chunkSize!==null && data.length!==this.chunkSize) throw Error('Nonuniform nonfinal chunks');
      this.chunkSize=data.length;
    }
    const final=index===total-1?data:this.parts.get(total-1);
    if(final!==undefined && this.chunkSize!==null && final.length>this.chunkSize) throw Error('Final chunk exceeds ordinary chunk');
    if(this.parts.has(index)) {
      if(this.parts.get(index)!==data) throw Error('Conflicting duplicate BBQr frame');
    } else {
      if(this.encoded+frame.length>LIMITS[type][0]) throw Error('Encoded BBQr session exceeds limit');
      this.parts.set(index,data); this.encoded+=frame.length;
    }
    const complete=this.parts.size===total;
    if(complete && this.result===null) {
      const chunks=[]; let length=0;
      const append=chunk=>{
        length+=chunk.length;
        if(length>LIMITS[type][1]) throw Error('Decoded BBQr session exceeds limit');
        chunks.push(chunk);
      };
      const inflater=encoding==='Z'?new Inflate({windowBits:-10,chunkSize:16384}):null;
      if(inflater) inflater.onData=append;
      for(let i=0;i<total;i++) {
        const raw=decodePart(this.parts.get(i),encoding);
        if(inflater) {
          if(inflater.ended) throw Error('Trailing compressed data');
          if(!inflater.push(raw,i===total-1) || inflater.err || inflater.strm.avail_in!==0) throw Error('Invalid or trailing raw-deflate stream');
        } else append(raw);
      }
      if(inflater && !inflater.ended) throw Error('Truncated raw-deflate stream');
      if(!length) throw Error('Empty BBQr payload');
      this.result=new Uint8Array(length);
      let offset=0; for(const chunk of chunks) {this.result.set(chunk,offset);offset+=chunk.length;}
    }
    return {received:this.parts.size,total,complete,type,...(complete?{bytes:this.result}: {})};
  }
}

/* One canvas/one frame at a time: no APNG or all-frame raster allocation. */
export function showBBQr(container,bytes,type,{version=15,interval=250,onError=()=>{},onCancel=()=>{}}={}) {
  if(!integer(interval,100,2000)) throw Error('Frame interval must be 100..2000 milliseconds');
  let encoded=encodeBBQr(bytes,type,{version}),cursor=0,active=true,paused=false,timer=null,generation=0;
  // Own the immutable public byte copy used when density changes.
  bytes=bytes.slice();
  const card=document.createElement('section');card.className='bbqr-card';
  const canvas=document.createElement('canvas');canvas.setAttribute('aria-label',`${type} BBQr transfer`);
  const progress=document.createElement('p');progress.setAttribute('aria-live','polite');
  const controls=document.createElement('div');controls.className='bbqr-controls';
  const pause=document.createElement('button');pause.type='button';pause.textContent='Pause';
  const cancel=document.createElement('button');cancel.type='button';cancel.textContent='Cancel transfer';
  const speed=document.createElement('select');speed.setAttribute('aria-label','QR frame interval');
  for(const ms of [...new Set([100,250,500,1000,2000,interval])].sort((a,b)=>a-b)) {const option=new Option(`${ms} ms`,String(ms));speed.add(option);}speed.value=String(interval);
  const density=document.createElement('select');density.setAttribute('aria-label','QR density');
  for(const v of [...new Set([10,15,20,25,30,35,40,version])].sort((a,b)=>a-b)) density.add(new Option(`Version ${v}`,String(v)));density.value=String(version);
  controls.append(pause,cancel,speed,density);card.append(canvas,progress,controls);container.replaceChildren(card);
  function stop(){if(!active)return;active=false;generation++;clearTimeout(timer);canvas.getContext('2d')?.clearRect(0,0,canvas.width,canvas.height);card.remove();bytes=null;encoded=null;}
  function fail(error){if(!active)return;stop();onError(error);}
  async function draw(){
    if(!active)return;
    const own=generation;
    try {
      await drawQR(canvas,encoded.frames[cursor],encoded.version);
      if(!active || own!==generation)return;
      progress.textContent=`Frame ${cursor+1} of ${encoded.frames.length} · ${type} · ${encoded.encoding}`;
      if(!paused && encoded.frames.length>1) timer=setTimeout(()=>{cursor=(cursor+1)%encoded.frames.length;draw();},interval);
    } catch(error){if(active && own===generation)fail(error);}
  }
  function setPaused(value){if(!active)return;paused=value;generation++;clearTimeout(timer);pause.textContent=paused?'Resume':'Pause';if(!paused)draw();}
  pause.onclick=()=>setPaused(!paused);
  cancel.onclick=()=>{stop();onCancel();};
  speed.onchange=()=>{interval=Number(speed.value);clearTimeout(timer);generation++;draw();};
  density.onchange=()=>{try{encoded=encodeBBQr(bytes,type,{version:Number(density.value)});cursor=0;clearTimeout(timer);generation++;draw();}catch(error){fail(error);}};
  draw();
  return {stop,pause:()=>setPaused(true),resume:()=>setPaused(false)};
}

/* Own getUserMedia and a local worker so cancellation is effective even while
 * permission/play/decode promises are pending. No callback after cancellation. */
export function startCamera(video,{types=['P','T','J'],onProgress=()=>{},onResult=()=>{},onError=()=>{},onFrame=null}={}) {
  const collector=new BBQrCollector(types);
  activeCameras.get(video)?.();
  let active=true,stream=null,worker=null,timer=null;
  function stop(){
    if(!active)return;active=false;clearTimeout(timer);collector.reset();
    if(activeCameras.get(video)===stop)activeCameras.delete(video);
    if(worker){worker.terminate();worker=null;}
    if(stream){for(const track of stream.getTracks())track.stop();stream=null;}
    video.pause();video.srcObject=null;window.removeEventListener('pagehide',stop);
    document.removeEventListener('visibilitychange',hidden);
  }
  function hidden(){if(document.hidden)stop();}
  function fail(error){if(!active)return;stop();onError(error instanceof Error?error:new Error(String(error)));}
  async function scan(){
    if(!active)return;
    try {
      const width=video.videoWidth,height=video.videoHeight;
      const scale=Math.min(1,1024/width,1024/height);
      const region={x:0,y:0,width,height,downScaledWidth:Math.max(1,Math.round(width*scale)),downScaledHeight:Math.max(1,Math.round(height*scale))};
      const result=await QrScanner.scanImage(video,{qrEngine:worker,scanRegion:region,returnDetailedScanResult:true});
      if(!active)return;
      if(onFrame)onFrame(result.data);
      if(!active)return;
      const progress=collector.add(result.data);
      onProgress(progress);
      if(!active)return;
      if(progress.complete){const value={type:progress.type,bytes:progress.bytes};stop();onResult(value);return;}
    }catch(error){
      if(!active)return;
      if(error!==QrScanner.NO_QR_CODE_FOUND){fail(error);return;}
    }
    if(active)timer=setTimeout(scan,80);
  }
  activeCameras.set(video,stop);
  window.addEventListener('pagehide',stop);document.addEventListener('visibilitychange',hidden);
  const ready=(async()=>{
    try {
      if(!navigator.mediaDevices?.getUserMedia)throw Error('Camera unavailable; use localhost/HTTPS or file transfer');
      const opened=await navigator.mediaDevices.getUserMedia({audio:false,video:{facingMode:{ideal:'environment'},width:{ideal:1280},height:{ideal:720}}});
      if(!active){for(const track of opened.getTracks())track.stop();return;}
      stream=opened;video.muted=true;video.playsInline=true;video.srcObject=stream;
      worker=createWorker();worker.onerror=event=>{event.preventDefault();fail(Error('QR worker failed'));};
      await video.play();if(active)scan();
    }catch(error){if(active){fail(error);throw error;}}
  })();
  // Consumers may await ready, but ignoring it must not leak an unhandled rejection.
  ready.catch(()=>{});
  return {stop,ready};
}
