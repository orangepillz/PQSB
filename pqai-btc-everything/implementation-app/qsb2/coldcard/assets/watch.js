'use strict';
const token = new URL(location.href).searchParams.get('t') || '';
const $ = id => document.getElementById(id);
let selected = null;
let rendered = null;
let autoScan = false;
let pollTimer = null;
const money = n => `${(Number(n) / 100000000).toFixed(8)} BTC`;
function notice(text) { $('notice').textContent = text; }
async function api(path, body) {
  const response = await fetch(path, {method: body === undefined ? 'GET' : 'POST', headers: {'X-Token': token, 'Content-Type':'application/json'}, body: body === undefined ? undefined : JSON.stringify(body), cache:'no-store'});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}
async function action(button, work) {
  button.disabled = true;
  try { await work(); } catch (error) { notice(error.message); } finally { button.disabled = false; }
}
async function refreshList() {
  const state = await api('/api/watch/wallets');
  $('wallets').replaceChildren();
  for (const wallet of state.wallets) {
    const button = document.createElement('button'); button.className = 'wallet' + (wallet.wallet_id === selected ? ' active' : '');
    const name = document.createElement('span'); name.textContent = wallet.label;
    const meta = document.createElement('small'); meta.textContent = `${wallet.network} · ${wallet.construction}`;
    button.append(name, meta); button.onclick = () => action(button, () => choose(wallet.wallet_id)); $('wallets').append(button);
  }
  if (!selected && state.wallets.length) await choose(state.wallets[0].wallet_id);
}
function rows(target, values) {
  $(target).replaceChildren();
  for (const fields of values) { const row = document.createElement('tr'); for (const field of fields) { const cell = document.createElement('td'); cell.textContent = String(field); row.append(cell); } $(target).append(row); }
}
async function choose(id) {
  if (selected !== id) { autoScan = false; $('received').textContent = ''; }
  rendered = null; $('detail').hidden = true;
  for(const key of ['receive','scan','rescan','rename']) $(key).disabled = true;
  selected = id; await detail();
}
async function detail() {
  const id = selected; if (!id) return;
  const wallet = await api('/api/watch/wallet', {wallet_id:id}); if (selected !== id) return;
  rendered = id;
  for(const key of ['receive','scan','rescan','rename']) $(key).disabled = false;
  $('empty').hidden = true; $('detail').hidden = false; $('wallet-name').textContent = wallet.label;
  $('network').textContent = wallet.network; $('identity').textContent = `Wallet ID ${wallet.wallet_id}`;
  $('profile').textContent = `${wallet.construction} · profile ${wallet.profile} (classical forgery-work label, not guaranteed quantum security)`;
  $('recovery').hidden = !wallet.allocation_disabled;
  $('recovery').textContent = 'Restored account: fresh allocation is disabled. Import a newly enrolled account from Q; old vaults remain visible for history.';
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
  $('scan').textContent = autoScan ? 'Pause scan after this chunk' : 'Refresh / continue scan';
  clearTimeout(pollTimer);
  if (wallet.scan_running) pollTimer = setTimeout(() => detail().catch(e => notice(e.message)), 1500);
  else if (autoScan && view?.status === 'scanning') { await api('/api/watch/scan', {wallet_id:id}); pollTimer = setTimeout(() => detail().catch(e => notice(e.message)), 1500); }
  else { autoScan = false; $('scan').textContent = 'Refresh / continue scan'; }
}
async function fileText(id, maximum) { const file=$(id).files[0]; if (!file) throw new Error('Choose a JSON file first.'); if (file.size>maximum) throw new Error('File exceeds the public import limit.'); return file.text(); }
$('import').onclick = () => action($('import'), async () => { const batch=await fileText('import-file',2097152); const wallet=await api('/api/watch/import',{batch,label:$('label').value.trim() || 'Q wallet'}); await choose(wallet.wallet_id); await refreshList(); notice('Public batch imported. Verify receiving information on Q.'); });
$('restore').onclick = () => action($('restore'), async () => { const backup=await fileText('restore-file',33554432); await api('/api/watch/restore',{backup}); await refreshList(); if(selected) await detail(); notice('Public backup restored with allocation quarantine.'); });
$('backup').onclick = () => action($('backup'), async () => { const response=await fetch('/api/watch/backup',{headers:{'X-Token':token},cache:'no-store'}); if(!response.ok) throw new Error('Public backup download failed.'); const blob=await response.blob(); if(blob.size>33554432) throw new Error('Public backup exceeds restore limit.'); const url=URL.createObjectURL(blob); const link=document.createElement('a'); link.href=url; link.download='pqsb-public-wallet-backup.json'; link.click(); setTimeout(()=>URL.revokeObjectURL(url),1000); notice('Public backup downloaded. Keep account coordinates for recovery.'); });
$('receive').onclick = () => action($('receive'), async () => { const id=selected; if(!id || rendered!==id) return; const key=`pqsb-allocation-${id}`; let request=sessionStorage.getItem(key); if(!request) {request=crypto.randomUUID(); sessionStorage.setItem(key,request);} const result=await api('/api/watch/allocate',{wallet_id:id,role:'receive',request_id:request}); sessionStorage.removeItem(key); if(selected !== id || rendered !== id) {notice('Allocation committed for the previously selected wallet.'); return;} $('received').textContent=`Receive vault ${result.index}\n${result.address || 'Legacy bare script (nonstandard miner submission):\n'+result.script_pubkey}`; await detail(); notice('Fresh vault allocation committed. Verify on Q before funding.'); });
$('scan').onclick = () => action($('scan'), async () => { if(autoScan) {autoScan=false; await detail(); return;} if(!selected || rendered!==selected)return; autoScan=true; await api('/api/watch/scan',{wallet_id:selected}); await detail(); });
$('rescan').onclick = () => action($('rescan'), async () => { if(!selected || rendered!==selected)return; autoScan=true; await api('/api/watch/scan',{wallet_id:selected,reset:true}); await detail(); });
$('rename').onclick = () => action($('rename'), async () => { if(!selected || rendered!==selected)return; const label=prompt('Wallet name', $('wallet-name').textContent); if(label===null)return; await api('/api/watch/rename',{wallet_id:selected,label}); await detail(); await refreshList(); });
refreshList().catch(error=>notice(error.message));
