'use strict';
const token = new URL(location.href).searchParams.get('t') || '';
const $ = id => document.getElementById(id);
let discoveryPlan=[], discoveryCancelled=false, discoveryQR=null, discoveryEpoch=0;
let recoveryRunning = false;
let selected = null;
let rendered = null;
let autoScan = false;
let pollTimer = null;
let currentWallet = null, currentRequest = null, cameraController = null, qrController = null, transferEpoch = 0;
const money = n => { const v=BigInt(n); return `${v/100000000n}.${String(v%100000000n).padStart(8,'0')} BTC`; };
function notice(text) { $('notice').textContent = text; }
async function api(path, body) {
  const response = await fetch(path, {method: body === undefined ? 'GET' : 'POST', headers: {'X-Token': token, 'Content-Type':'application/json'}, body: body === undefined ? undefined : JSON.stringify(body), cache:'no-store'});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}
async function action(button, work) {
  button.disabled = true; button.dataset.busy='1';
  try { await work(); } catch (error) { notice(error.message); } finally { delete button.dataset.busy; button.disabled = false; applyGates(); }
}
let setupStep = null, walletCount = 0, setupRequested = false;
function openSetup(step = null) {
  stopTransfers(); setupRequested = true; setupStep = step;
  $('onboarding').hidden = false;
  $('setup-choices').hidden = step !== null;
  $('setup-work').hidden = step === null;
  $('setup-back').textContent = step === 'discover' ? '← Back to connecting your wallet' : '← Other setup options';
  $('empty').hidden = step !== null;
  $('setup-close').hidden = walletCount === 0;
  $('detail').hidden = true;
  for (const name of ['connect', 'restore', 'discover']) $('setup-'+name+'-panel').hidden = step !== name;
  $('setup-title').textContent = step === null ? 'Connect your public wallet' : ({connect:'Connect your hardware wallet',restore:'Restore your public wallets',discover:'Discover your existing wallet'})[step];
  $('setup-title').focus({preventScroll:true});
}
function finishSetup() {
  if (!walletCount || !currentWallet) return;
  discoveryCancelled = true; stopTransfers(); setupRequested = false; setupStep = null;
  $('onboarding').hidden = true;
  $('wallet-switcher').hidden = false;
  $('detail').hidden = rendered !== selected;
}
for (const step of ['connect','restore','discover']) $('setup-'+step).onclick = () => openSetup(step);
$('setup-back').onclick = () => {discoveryCancelled = true; openSetup(setupStep === 'discover' ? 'connect' : null);};
$('setup-close').onclick = finishSetup;
$('add-wallet').onclick = () => openSetup();
$('replenish-wallet').onclick = () => openSetup('connect');
async function refreshList() {
  const state = await api('/api/watch/wallets');
  walletCount = state.wallets.length;
  $('wallet-switcher').hidden = walletCount === 0;
  $('setup-close').hidden = walletCount === 0;
  $('wallets').replaceChildren();
  for (const wallet of state.wallets) {
    const button = document.createElement('button'); button.dataset.walletId=wallet.wallet_id; button.className = 'wallet' + (wallet.wallet_id === selected ? ' active' : '');
    const name = document.createElement('span'); name.textContent = wallet.label;
    const meta = document.createElement('small'); meta.textContent = `${wallet.network} · ${wallet.construction} · seed-only public discovery`;
    button.append(name, meta); button.onclick = () => action(button, async () => {setupRequested = false; await choose(wallet.wallet_id); finishSetup();}); $('wallets').append(button);
  }
  if (!selected && state.wallets.length) await choose(state.wallets[0].wallet_id);
  if (walletCount && !setupRequested) finishSetup();
}
function rows(target, values) {
  $(target).replaceChildren();
  for (const fields of values) { const row = document.createElement('tr'); for (const field of fields) { const cell = document.createElement('td'); cell.textContent = String(field); row.append(cell); } $(target).append(row); }
}
async function choose(id) {
  if (selected !== id) { autoScan = false; $('received').textContent = ''; stopTransfers(); currentRequest=null; currentWallet=null; }
  rendered = null; $('detail').hidden = true;
  for(const key of ['receive','scan','rescan','rename']) $(key).disabled = true;
  selected = id; await detail();
  if (walletCount && !setupRequested) finishSetup();
}
async function detail() {
  const id = selected; if (!id) return;
  const wallet = await api('/api/watch/wallet', {wallet_id:id}); if (selected !== id) return;
  currentWallet = wallet;
  rendered = id;
  for(const button of $('wallets').querySelectorAll('button')) button.classList.toggle('active',button.dataset.walletId===id);
  for(const key of ['receive','scan','rescan','rename']) $(key).disabled = false;
  $('empty').hidden = true; $('detail').hidden = setupRequested; $('wallet-name').textContent = wallet.label;
  $('network').textContent = wallet.network; $('identity').textContent = `Wallet ID ${wallet.wallet_id}`;
  $('profile').textContent = `${wallet.construction} · profile ${wallet.profile} (classical forgery-work label, not guaranteed quantum security)`;
  $('recovery').hidden = !wallet.allocation_disabled;
  $('discovery-coverage').textContent=JSON.stringify(wallet.discovery,null,2);
  $('with-change').disabled=wallet.discovery_only;
  if(wallet.discovery_only)$('with-change').checked=false;
  $('recovery').textContent = wallet.discovery_only ? 'Discovery only: keys and funds can be located, but trusted one-time history is still required on your device. No fresh receive/change allocation. Sweep PSBT preparation grants no authority.' : 'Restored account: fresh allocation is disabled. Fresh allocation requires a device with trusted signing history; old vaults remain visible for history.';
  $('receive').disabled = wallet.allocation_disabled;
  const counts = role => wallet.vaults.filter(v => v.role === role && v.state === 'available').length;
  $('pools').textContent = `${counts('receive')} receive / ${counts('change')} change vaults available in this finite pool.`;
  $('issued').replaceChildren();
  for(const vault of wallet.vaults.filter(v=>v.state !== 'available')) { const line=document.createElement('p'); line.textContent=`${vault.role} ${vault.index} (${vault.state}): ${vault.address || vault.script_pubkey}`; $('issued').append(line); }
  const view = wallet.observation;
  for (const key of ['confirmed','pending','available']) $(key).textContent = view ? money(view[key]) : '—';
  $('chain-status').textContent = view ? `${view.status} · scanned ${view.scanned_height} / ${view.tip_height ?? '?'} · ${view.provisional ? 'balances provisional' : 'complete observed history'} · checked ${new Date(view.checked_at * 1000).toLocaleString()}${view.error ? ' · '+view.error : ''}` : 'Not scanned. Configure the local Core backend, then refresh.';
  rows('utxos', (view?.utxos || []).map(u => [u.outpoint,u.value,`${u.status} · ${u.confirmations} conf${!u.mature ? ' · immature' : ''}${u.pending_spenders.length ? ' · pending spend' : ''}`,`${u.role} ${u.index}`]));
  rows('history', (view?.history || []).map(t => [t.txid,t.status,t.received]));
  renderPayments(wallet); applyGates();
  $('scan').textContent = autoScan ? 'Pause scan after this chunk' : 'Refresh / continue scan';
  clearTimeout(pollTimer);
  if (wallet.scan_running) pollTimer = setTimeout(() => detail().catch(e => notice(e.message)), 1500);
  else if (autoScan && view?.status === 'scanning') { await api('/api/watch/scan', {wallet_id:id}); pollTimer = setTimeout(() => detail().catch(e => notice(e.message)), 1500); }
  else { autoScan = false; $('scan').textContent = 'Refresh / continue scan'; }
}
async function fileText(id, maximum) { const file=$(id).files[0]; if (!file) throw new Error('Choose a JSON file first.'); if (file.size>maximum) throw new Error('File exceeds the public import limit.'); return file.text(); }
$('import').onclick = () => action($('import'), async () => { const batch=await fileText('import-file',2097152); const wallet=await api('/api/watch/import',{batch,label:$('label').value.trim() || 'Hardware wallet'}); await choose(wallet.wallet_id); await refreshList(); finishSetup(); notice('Public batch imported. Verify receiving information on your device.'); });
$('restore').onclick = () => action($('restore'), async () => { const backup=await fileText('restore-file',33554432); await api('/api/watch/restore',{backup}); await refreshList(); if(selected) await detail(); finishSetup(); notice('Public backup restored with allocation quarantine.'); });
$('backup').onclick = () => action($('backup'), async () => { const response=await fetch('/api/watch/backup',{headers:{'X-Token':token},cache:'no-store'}); if(!response.ok) throw new Error('Public backup download failed.'); const blob=await response.blob(); if(blob.size>33554432) throw new Error('Public backup exceeds restore limit.'); const url=URL.createObjectURL(blob); const link=document.createElement('a'); link.href=url; link.download='pqsb-public-wallet-backup.json'; link.click(); setTimeout(()=>URL.revokeObjectURL(url),1000); notice('Public backup downloaded. Keep it to preserve your labels and history.'); });
$('receive').onclick = () => action($('receive'), async () => { const id=selected; if(!id || rendered!==id) return; const key=`pqsb-allocation-${id}`; let request=sessionStorage.getItem(key); if(!request) {request=crypto.randomUUID(); sessionStorage.setItem(key,request);} const result=await api('/api/watch/allocate',{wallet_id:id,role:'receive',request_id:request}); sessionStorage.removeItem(key); if(selected !== id || rendered !== id) {notice('Allocation committed for the previously selected wallet.'); return;} $('received').textContent=`Receive vault ${result.index}\n${result.address || 'Legacy bare script (nonstandard miner submission):\n'+result.script_pubkey}`; await detail(); notice('Fresh vault allocation committed. Verify on your device before funding.'); });
$('scan').onclick = () => action($('scan'), async () => { if(autoScan) {autoScan=false; await detail(); return;} if(!selected || rendered!==selected)return; autoScan=true; await api('/api/watch/scan',{wallet_id:selected}); await detail(); });
$('rescan').onclick = () => action($('rescan'), async () => { if(!selected || rendered!==selected)return; autoScan=true; await api('/api/watch/scan',{wallet_id:selected,reset:true}); await detail(); });
$('rename').onclick = () => action($('rename'), async () => { if(!selected || rendered!==selected)return; const label=prompt('Wallet name', $('wallet-name').textContent); if(label===null)return; await api('/api/watch/rename',{wallet_id:selected,label}); await detail(); await refreshList(); });
refreshList().catch(error=>notice(error.message));

function stopDiscoveryQR() {
  discoveryEpoch++;
  if(discoveryQR){discoveryQR.stop();discoveryQR=null;}
  $('discovery-display').replaceChildren();
}
function stopTransfers() {
  stopDiscoveryQR();
  transferEpoch++; cameraController?.stop(); cameraController=null; qrController?.stop(); qrController=null;
  $('camera-panel').hidden=true; $('camera-video').srcObject=null; $('qr-display').replaceChildren();
}
function requestBody(record=currentRequest) {
  if(!record || rendered!==selected || record.wallet_id!==selected) throw new Error('Select the original request in this wallet first.');
  return {wallet_id:record.wallet_id,request_id:record.request_id,flow:record.kind};
}
function applyGates() {
  $('discovery-scan').disabled=recoveryRunning;$('discovery-scan-cancel').disabled=!recoveryRunning;
  const valid=!!currentWallet && rendered===selected && currentWallet.wallet_id===selected;
  const request=valid && currentRequest?.wallet_id===selected ? currentRequest : null;
  const gates={receive:!valid || currentWallet?.allocation_disabled,scan:!valid,rescan:!valid,rename:!valid,
    'prepare-payment':!valid || (currentWallet?.allocation_disabled && !currentWallet?.discovery_only) || !$('spend-input').value,
    'prepare-funding':!valid || currentWallet?.allocation_disabled || !$('funding-vault').value,
    'request-qr':!request || request.state==='cancelled','request-download':!request || request.state==='cancelled',
    'request-scan':!request || request.state==='cancelled' || !currentWallet?.verification_configured,
    'request-upload':!request || request.state==='cancelled' || !currentWallet?.verification_configured,
    'request-cancel':!request || !['prepared','awaiting-signature'].includes(request.state),
    'request-reverify':!request?.verification_required || !currentWallet?.verification_configured,
    'result-psbt':!request?.verified,'result-tx':!request?.verified,'request-preflight':!request?.verified,
    'request-broadcast':!request?.verified || request?.kind!=='payment' || currentWallet?.construction!=='segwit-pins' || ['confirmed','conflicted'].includes(request?.state)};
  for(const [id,disabled] of Object.entries(gates)) $(id).disabled=!!disabled || $(id).dataset.busy==='1';
}
function renderPayments(wallet) {
  const previous=$('spend-input').value;
  $('spend-input').replaceChildren();
  const requests=[...(wallet.payments || []),...(wallet.fundings || [])];
  const used=new Set((wallet.payments || []).map(r=>`${r.role}:${r.index}`));
  const view=wallet.observation;
  const fresh=view && view.complete_history && !view.provisional && Date.now()/1000-view.checked_at<=120;
  const coins=fresh ? view.utxos.filter(u=>u.status==='confirmed' && u.mature && !u.pending_spenders.length && !used.has(`${u.role}:${u.index}`)) : [];
  for(const coin of coins) { const o=document.createElement('option');o.value=coin.outpoint;o.textContent=`${coin.role} ${coin.index} · ${coin.value} sats · ${coin.outpoint}`;$('spend-input').append(o); }
  if(coins.some(u=>u.outpoint===previous)) $('spend-input').value=previous;
  $('prepare-status').textContent=coins.length ? 'Choose an adequate fee before signing; the vault cannot authorize a fee replacement.' : 'Refresh complete history to select a confirmed, mature vault without a previous payment intent.';
  $('legacy-funding').hidden=wallet.construction!=='legacy';
  const priorVault=$('funding-vault').value; $('funding-vault').replaceChildren();
  const funded=new Set((wallet.fundings || []).map(r=>`${r.role}:${r.index}`));
  for(const v of wallet.vaults.filter(v=>v.role==='receive' && v.state==='available' && !funded.has(`${v.role}:${v.index}`))) {
    const o=document.createElement('option');o.value=`${v.role}:${v.index}`;o.textContent=`Receive vault ${v.index} · ${v.state}`;$('funding-vault').append(o);
  }
  if([...$('funding-vault').options].some(o=>o.value===priorVault)) $('funding-vault').value=priorVault;
  $('requests').replaceChildren();
  if(!requests.length) $('requests').textContent='No prepared requests yet.';
  for(const record of requests) {
    const b=document.createElement('button');b.className='request-choice secondary';b.textContent=`${record.kind==='funding'?'Legacy funding':'Payment'} · ${record.amount} sats · ${record.state} · vault ${record.index}`;
    b.onclick=()=>{stopTransfers();currentRequest=record;$('signed-file').value='';$('policy-status').textContent='';renderRequest();};$('requests').append(b);
  }
  if(currentRequest?.wallet_id===wallet.wallet_id) currentRequest=requests.find(r=>r.request_id===currentRequest.request_id && r.kind===currentRequest.kind) || null;
  $('verification-status').textContent=wallet.verification_configured ? 'Independent transaction verification is configured.' : 'Signed-result verification is unavailable. Start the app with --watch-consensus-verifier pointing to qsb_verify.';
  renderRequest();
}
function renderRequest() {
  const r=currentRequest;
  $('request-detail').hidden=!r || r.wallet_id!==selected;
  if(!r) {applyGates();return;}
  $('request-title').textContent=`${r.kind==='funding'?'Legacy funding':'Payment'} · ${r.request_id}`;
  $('request-summary').textContent=`Vault: ${r.role} ${r.index}\n${r.outpoint ? 'Input: '+r.outpoint+'\n':''}${r.recipient ? 'Recipient: '+r.recipient+'\n':''}Amount: ${r.amount} sats\nFee: ${r.fee} sats\nChange: ${r.change ? (r.change.address || `${r.change.amount} sats to ${r.change.role} ${r.change.index}`) : 'none'}${r.txid ? '\nTransaction: '+r.txid : ''}`;
  $('request-state').textContent=`${r.state}${r.verified ? ' · approved fields matched and consensus verified' : ' · awaiting an independently verified result'}. ${r.kind==='funding' || currentWallet?.construction==='legacy' ? 'Legacy requires separate nonstandard miner submission.' : 'Broadcast only after reviewing the completed transaction.'}`;
  applyGates();
}
function satoshis(id, positive=false) {
  const value=$(id).value.trim();
  if(!/^(0|[1-9][0-9]*)$/.test(value)) throw new Error('Enter whole satoshis without decimals or separators.');
  const number=BigInt(value);
  if(number>2100000000000000n || (positive && number===0n)) throw new Error('Amount is outside the supported range.');
  return Number(number);
}
const toHex=bytes=>Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
function fromHex(value) {
  if(typeof value!=='string' || value.length>1024000 || !/^(?:[0-9a-fA-F]{2})+$/.test(value)) throw new Error('Invalid binary response.');
  return Uint8Array.from(value.match(/../g),x=>parseInt(x,16));
}
async function readBinary(file, maximum=512000) {
  if(!file) throw new Error('Choose a binary PSBT or transaction file first.');
  if(file.size>maximum*2) throw new Error('File exceeds the transfer limit.');
  const data=file.name.toLowerCase().endsWith('.hex') ? fromHex((await file.text()).trim()) : new Uint8Array(await file.arrayBuffer());
  if(data.length>maximum) throw new Error('File exceeds the transfer limit.');
  return data;
}
function downloadBinary(bytes,name) {
  const url=URL.createObjectURL(new Blob([bytes],{type:'application/octet-stream'}));
  const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function pendingId(key, intent) {
  const full='pqsb-request-'+key, stored=JSON.parse(sessionStorage.getItem(full) || 'null');
  if(stored && stored.intent===intent) return stored.id;
  const id=crypto.randomUUID();sessionStorage.setItem(full,JSON.stringify({id,intent}));return id;
}
async function showRequestQR() {
  const body=requestBody(), epoch=++transferEpoch;
  cameraController?.stop();qrController?.stop();$('camera-panel').hidden=true;
  const data=await api('/api/watch/request/psbt',body); const transport=await import('/transport.js');
  if(epoch!==transferEpoch || selected!==body.wallet_id || currentRequest?.request_id!==body.request_id) return;
  qrController=transport.showBBQr($('qr-display'),fromHex(data.hex),'P',{onError:e=>notice(e.message),onCancel:()=>{qrController=null;}});
  await detail();notice('Scan every BBQr frame on your device, then review and approve there.');
}
async function scanBBQr(types,title,onResult) {
  stopTransfers(); const epoch=transferEpoch;
  const transport=await import('/transport.js'); if(epoch!==transferEpoch)return;
  $('camera-panel').hidden=false;$('camera-title').textContent=title;$('camera-progress').textContent='Requesting camera access…';
  cameraController=transport.startCamera($('camera-video'),{types,
    onProgress:p=>{if(epoch===transferEpoch)$('camera-progress').textContent=`${p.received} / ${p.total} frames`;},
    onError:e=>{if(epoch===transferEpoch){stopTransfers();notice(e.message || String(e));}},
    onResult:async r=>{if(epoch!==transferEpoch)return;cameraController=null;$('camera-panel').hidden=true;try{await onResult(r);}catch(e){notice(e.message);}}});
  await cameraController.ready;
}
async function acceptSigned(bytes,type,body) {
  const record=await api('/api/watch/request/result',{...body,type,hex:toHex(bytes)});
  if(selected===body.wallet_id && currentRequest?.request_id===body.request_id) {currentRequest=record;await detail();}
  notice('Returned transaction matches the selected request and passed independent consensus verification.');
}
$('camera-cancel').onclick=()=>{stopTransfers();notice('Scan cancelled. Any device authorization remains committed; re-export the identical result.');};
$('import-qr').onclick=()=>action($('import-qr'),()=>scanBBQr(['J'],'Scan device public wallet export',async r=>{
  const batch=new TextDecoder('utf-8',{fatal:true}).decode(r.bytes);
  const wallet=await api('/api/watch/import',{batch,label:$('label').value.trim() || 'Hardware wallet'});
  await choose(wallet.wallet_id);await refreshList();finishSetup();notice('Public wallet BBQr imported. Compare its identity on your device.');
}));
$('prepare-payment').onclick=()=>action($('prepare-payment'),async()=>{
  if(rendered!==selected)return;const id=selected;
  const body={wallet_id:id,outpoint:$('spend-input').value,recipient:$('recipient').value.trim(),amount:satoshis('amount',true),fee:satoshis('fee'),change:$('with-change').checked};
  if($('funding-file').files[0]) body.funding_hex=toHex(await readBinary($('funding-file').files[0]));
  body.request_id=pendingId('payment-'+id,JSON.stringify(body));
  const record=await api('/api/watch/payment/prepare',body);
  if(selected===id){currentRequest=record;await detail();}notice('Payment prepared. The input and change reservations are permanent; scan this PSBT on your device.');
});
$('prepare-funding').onclick=()=>action($('prepare-funding'),async()=>{
  if(rendered!==selected)return; const id=selected,[role,index]=$('funding-vault').value.split(':');
  const files=[...$('funding-previous').files];if(files.length>256 || files.reduce((n,f)=>n+f.size,0)>1024000)throw new Error('Previous transaction files exceed the supported limit.');
  const body={wallet_id:id,role,index,amount:satoshis('funding-amount',true),fee:satoshis('funding-fee'),external_change_address:$('funding-change').value.trim() || null};
  const template=$('funding-template').files[0];
  body.template_hex=toHex(await readBinary(template));body.previous_hex=await Promise.all(files.map(async f=>toHex(await readBinary(f))));
  body.request_id=pendingId('funding-'+id,JSON.stringify(body));const record=await api('/api/watch/funding/prepare',body);
  if(selected===id){currentRequest=record;await detail();}notice('Funding PSBT prepared for an external signer. Return a finalized PSBT or transaction; arrange Legacy miner submission separately.');
});
$('request-qr').onclick=()=>action($('request-qr'),showRequestQR);
$('request-download').onclick=()=>action($('request-download'),async()=>{const body=requestBody();const data=await api('/api/watch/request/psbt',body);downloadBinary(fromHex(data.hex),`${body.request_id}.psbt`);if(selected===body.wallet_id)await detail();});
$('request-scan').onclick=()=>action($('request-scan'),async()=>{const body=requestBody();await scanBBQr(['P','T'],'Scan the signed result from your device',r=>acceptSigned(r.bytes,r.type,body));});
$('request-upload').onclick=()=>action($('request-upload'),async()=>{const body=requestBody(),bytes=await readBinary($('signed-file').files[0]);const kind=bytes.length>=5 && toHex(bytes.slice(0,5))==='70736274ff' ? 'P' : 'T';await acceptSigned(bytes,kind,body);});
$('request-cancel').onclick=()=>action($('request-cancel'),async()=>{const body=requestBody();stopTransfers();const record=await api('/api/watch/request/cancel',body);if(selected===body.wallet_id){currentRequest=record;await detail();}notice('Request cancelled. Its input and change remain reserved; cancellation does not undo device signing.');});
for(const [id,type] of [['result-psbt','P'],['result-tx','T']]) $(id).onclick=()=>action($(id),async()=>{const body=requestBody();const data=await api('/api/watch/request/export',{...body,type});downloadBinary(fromHex(data.hex),`${body.request_id}-final.${type==='P'?'psbt':'txn'}`);});
$('request-preflight').onclick=()=>action($('request-preflight'),async()=>{const body=requestBody();const result=await api('/api/watch/request/preflight',body);if(selected===body.wallet_id && currentRequest?.request_id===body.request_id)$('policy-status').textContent=result.allowed ? 'Core currently accepts this transaction. No broadcast has occurred.' : `Core rejects ordinary submission: ${result.reason}. The vault remains authorized for this exact transaction.`;});
$('request-broadcast').onclick=()=>action($('request-broadcast'),async()=>{const body=requestBody();const record=await api('/api/watch/request/broadcast',body);if(selected===body.wallet_id){currentRequest=record;await detail();}notice('Verified transaction submitted to local Core. Refresh history to track confirmation.');});
window.addEventListener('pagehide',stopTransfers);

$('request-reverify').onclick=()=>action($('request-reverify'),async()=>{const body=requestBody();const record=await api('/api/watch/request/reverify',body);if(selected===body.wallet_id){currentRequest=record;await detail();}notice('Restored result reconciled with the original request and independently consensus-verified.');});

// Discovery is public range enumeration, never an address/authority allocation.
$('discovery-plan').onclick=()=>action($('discovery-plan'),async()=>{
  const value=await api('/api/watch/discovery/plan',{network:$('discovery-network').value,account_start:$('discovery-account').value,
    account_count:Number($('discovery-accounts').value),start:$('discovery-start').value,count:Number($('discovery-count').value)});
  discoveryPlan=value.requests;$('discovery-requests').replaceChildren();
  discoveryPlan.forEach((r,i)=>{const o=document.createElement('option');o.value=String(i);o.textContent=`Account ${r.account_index} · ${r.construction} ${r.profile} · ${r.role} ${r.start} + ${r.count}`;$('discovery-requests').append(o);});
  $('discovery-progress').textContent=`${discoveryPlan.length} requests planned; no coverage imported yet. Requests do not authorize signing.`;
});
async function discoveryRequest(){
  const request=discoveryPlan[Number($('discovery-requests').value)];if(!request)throw Error('Plan a discovery interval first.');
  return api('/api/watch/discovery/request',{request});
}
$('discovery-download').onclick=()=>action($('discovery-download'),async()=>{const data=await discoveryRequest();downloadBinary(fromHex(data.hex),'pqsb-discovery-request.json');});
$('discovery-qr').onclick=()=>action($('discovery-qr'),async()=>{
  stopDiscoveryQR();const epoch=discoveryEpoch;
  const data=await discoveryRequest();if(epoch!==discoveryEpoch)return;
  const {showBBQr}=await import('/transport.js');if(epoch!==discoveryEpoch)return;
  discoveryQR=showBBQr($('discovery-display'),fromHex(data.hex),'J');
});
$('discovery-cancel').onclick=()=>{discoveryCancelled=true;stopDiscoveryQR();};
$('discovery-import').onclick=()=>action($('discovery-import'),async()=>{
  const file=$('discovery-file').files[0];if(!file)throw Error('Choose a device public NDJSON export.');
  if(file.size>67108864)throw Error('Use bulk export files of at most 64 MiB.');
  discoveryCancelled=false;const reader=file.stream().getReader(),decoder=new TextDecoder('utf-8',{fatal:true});let pending='',count=0,last=null;
  async function line(text){if(!text || new TextEncoder().encode(text).length>2097152 || count>=4096)throw Error('Invalid/oversized public line or more than 4096 batches. Earlier batches remain imported.');
    last=await api('/api/watch/discovery/import',{batch:text,label:$('label').value.trim()||'Recovered hardware wallet'});count++;$('discovery-progress').textContent=`${count} batches imported; exact coverage preserved. Signing authority not restored.`;}
  try{while(!discoveryCancelled){const chunk=await reader.read();pending+=decoder.decode(chunk.value||new Uint8Array(),{stream:!chunk.done});
    let end;while((end=pending.indexOf('\n'))>=0 && !discoveryCancelled){await line(pending.slice(0,end));pending=pending.slice(end+1);}
    if(pending.length>2097152)throw Error('Oversized public line; earlier batches remain imported.');
    if(chunk.done){if(pending&&!discoveryCancelled)await line(pending);break;}}
  }finally{await reader.cancel();reader.releaseLock();await refreshList();if(last)await choose(last.wallet_id);}
  $('discovery-progress').textContent=`${discoveryCancelled?'Cancelled':'Imported'}: ${count} batches retained. Reimport to resume; scan Core for exact chain coverage.`;
});
window.addEventListener('pagehide',()=>{discoveryCancelled=true;});

let recoveryPoll=null, recoveryPollEpoch=0;
async function recoveryStatus() {
  const network=$('discovery-network').value, epoch=++recoveryPollEpoch;
  clearTimeout(recoveryPoll);recoveryPoll=null;
  const status=await api('/api/watch/discovery/scan/status',{network});
  if(epoch!==recoveryPollEpoch || network!==$('discovery-network').value)return;
  $('discovery-scan-progress').textContent=`${network}: ${status.status} · ${status.completed_wallets||0}/${status.total_wallets||0} wallets this round · ${status.rounds||0} rounds · ${status.body_fetches||0} body fetches. ${status.message||''}`;
  recoveryRunning=!!status.running;
  $('discovery-scan').disabled=recoveryRunning;$('discovery-scan-cancel').disabled=!status.running;
  // The bulk job does not start the selected wallet's ordinary scan loop.
  // detail() retains its own selection guard and renders the newly saved UTXOs.
  if(selected && currentWallet?.network===network) await detail();
  if(epoch!==recoveryPollEpoch || network!==$('discovery-network').value)return;
  if(status.running)recoveryPoll=setTimeout(()=>recoveryStatus().catch(error=>notice(error.message)),1000);
}
$('discovery-scan').onclick=()=>action($('discovery-scan'),async()=>{
  await api('/api/watch/discovery/scan',{network:$('discovery-network').value});await recoveryStatus();
});
$('discovery-scan-cancel').onclick=()=>action($('discovery-scan-cancel'),async()=>{
  await api('/api/watch/discovery/scan/cancel',{network:$('discovery-network').value});await recoveryStatus();
});
$('discovery-network').addEventListener('change',()=>recoveryStatus().catch(error=>notice(error.message)));
window.addEventListener('pagehide',()=>{recoveryPollEpoch++;clearTimeout(recoveryPoll);});
recoveryStatus().catch(error=>notice(error.message));
