#!/usr/bin/env python3
"""tools/pqsb_app.py: a small local page that walks through a spend of PQSB on your own machine, in either mode:
Legacy PQSB (the legacy lock with four components) or SegWit PQSB (the P2WSH lock with pins), at the level you choose, with the
expected time to sign at that level on the hardware you choose.

    python3 tools/pqsb_app.py                   opens the page (127.0.0.1 only) and prints its address
    python3 tools/pqsb_app.py --self-test       both modes through the page's own calls, on a throwaway regtest node
                                                (needs BITCOIN_BIN); --legacy-level and --segwit-level set the levels

The page runs the repository's own commands, unchanged:
    SegWit PQSB   p2wsh new      makes the lock: LOCK.json in the folder you choose, mode 600, and its P2WSH address,
                                 which any wallet can pay
                  p2wsh spend    the search and the spend, checked by the model and the consensus library; the spend
                                 is standard, so any node relays it
    Legacy PQSB   legacy new     makes the lock; a wallet cannot pay its 10 kB bare script, so the page gives an
                                 ordinary deposit address (P2WPKH, its key in DEPOSIT.key.json, mode 600) instead
                  legacy fundtx  the funding transaction from the payment to the deposit address; or, under Advanced,
                                 unsigned for your wallet, or signed with a key file of yours
                  legacy spend   the search and the spend; both transactions are nonstandard and go to a miner directly
    p2wsh rate, legacy rate      this machine's rates, for the time estimates
and, on regtest, a node of its own whose wallet of play coins pays the vault and mines its transactions.

The time to sign is the expected tries of the level at the rates of the hardware: the machines measured in
qsb2/estimates.py, or this machine's own rates once measured. A single search varies widely around it.

The page never reads LOCK.json or a key file: it passes their paths to the commands. It listens on 127.0.0.1 only,
takes no request without the token in the address it prints, and answers only to that host name. It reaches the
network only when you ask it to: Fetch asks mempool.space for your payment's transaction by its txid, and the Explorer
tab downloads the explorer's index.json (docs/explorer.md), from PQSB_EXPLORER_INDEX. Everyone downloads the
same whole index, so its server does not learn which transaction you look at.
"""
import argparse
import atexit
import base64
import json
import math
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from qsb2 import check, ecc, estimates, legacy_four, p2wsh_pins, solver  # noqa: E402
from qsb2 import tx as txm  # noqa: E402
from qsb2.script import hash160  # noqa: E402

MODES = {'legacy': legacy_four, 'segwit': p2wsh_pins}
LOCKS = {'legacy': legacy_four.Lock, 'segwit': p2wsh_pins.PinLock}
LEVELS = {m: [str(b) for b in sorted(mod.LEVELS)] for m, mod in MODES.items()}
DEFAULT_LEVEL = {'legacy': '124', 'segwit': '80'}            # the levels a new vault starts at
NETWORKS = ('main', 'regtest')
FILES = dict(lock='LOCK.json', kind='LOCK.kind.txt', address='LOCK.address.txt', deposit_key='DEPOSIT.key.json',
             deposit='DEPOSIT.address.txt', unsigned='FUND.unsigned.hex', funding='FUND.hex',
             outpoint='FUND.outpoint.txt', prev='PREV.hex', spend='LOCK.spend.hex',
             mined='LOCK.spend.mined.txt')            # the spend's txid and block, once it is known to be mined
FETCH = 'https://mempool.space/api/tx/{}/hex'
STATUS = 'https://mempool.space/api/tx/{}/status'
PUSH_PAGES = ('https://mempool.space/tx/push', 'https://blockstream.info/tx/push')   # pages that broadcast a raw transaction
# The explorer's index (python3 -m qsb2 scan, docs/explorer.md): a URL, or an index.json on this computer.
EXPLORER_INDEX = os.environ.get('PQSB_EXPLORER_INDEX', 'https://quantum.espressosys.com/index.json')
EXPLORER_PAGE = os.path.join(ROOT, 'explorer', 'index.html')
EXPLAINER_PAGE = os.path.join(ROOT, 'tools', 'explainer.html')   # the How it works tab: the toy lock, step by step
INDEX_MAX = 32 << 20                         # bytes: far above any real index, so a wrong address cannot fill memory

# Which machine of qsb2/estimates.py the solver built here stands for, if any.
BUILD_HARDWARE = {'search_metal': 'm3-gpu', 'search': 'rtx5090', 'search_armsha_cpu': 'm3-cpu', 'search_shani_cpu': 'x86-cpu'}

TOKEN = secrets.token_urlsafe(24)
STATE = dict(home=os.path.expanduser('~/pqsb'), folder=os.path.expanduser('~/pqsb/vault-01'), network='main', mode='segwit',
             level=DEFAULT_LEVEL['segwit'], hardware='auto', bitcoin_bin=os.environ.get('BITCOIN_BIN', ''), explorer=EXPLORER_INDEX)
SETTINGS = os.path.join(os.path.expanduser(os.environ.get('XDG_CONFIG_HOME') or '~/.config'), 'pqsb', 'settings.json')
MEASURE_SECONDS = 10                         # how long Measure this machine runs the search
MEASURED = {}                                # mode -> dict(rates=..., build=...), this machine's rates once measured
JOB = dict(kind=None, running=False, code=None, log=[], started=None, ended=None)
JOB_LOCK = threading.Lock()
_INDEX = dict(src=None, body=None, etag=None, modified=None, at=None)   # the last copy of the explorer's index
_INDEX_LOCK = threading.Lock()
_LOCKS, _FUND_VBYTES = {}, {}


def path(name):
    return os.path.join(STATE['folder'], FILES[name])


def read_text(name):
    try:
        with open(path(name)) as f: return f.read().strip()
    except OSError:
        return ''


def write_file(name, text, mode=0o644, new=False):
    os.makedirs(STATE['folder'], exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if new else os.O_TRUNC)
    fd = os.open(path(name), flags, mode)
    with os.fdopen(fd, 'w') as f: f.write(text.strip() + '\n')


def lock_of(mode, level):
    """A lock of this level with fresh secrets, for its figures only: they depend on the level, not on the secrets."""
    if (mode, level) not in _LOCKS: _LOCKS[(mode, level)] = LOCKS[mode].level(int(level))
    return _LOCKS[(mode, level)]


def funding_vbytes(level):
    """Legacy: the funding transaction's virtual size at this level, from the deposit coin with no change: one P2WPKH
    input (a 72-byte signature and a key) and one output paying the level's script."""
    if level not in _FUND_VBYTES:
        t = txm.Tx(2, 0); t.inputs.append(txm.Input('00' * 32, 0, 0xfffffffd, witness=[bytes(72), bytes(33)]))
        t.outputs.append((0, lock_of('legacy', level).script))
        _FUND_VBYTES[level] = t.vsize()
    return _FUND_VBYTES[level]


def payout_script(to):
    """The script the address `to` pays on the vault's network, or ValueError when it is not an address of it."""
    try: return txm.script_of_address(to, STATE['network'])
    except (ValueError, IndexError, OverflowError):
        net = 'mainnet' if STATE['network'] == 'main' else STATE['network']
        raise FieldError('to', f'That is not a {net} address. This vault is on {net}: enter a {net} address of yours.')


def spend_vbytes(mode, level, to=None):
    """The most virtual bytes the spend can take when it pays `to`, from the lock's own sizes: at most 1 vB (SegWit) or
    a few bytes (Legacy) above the spend itself, so a fee rate times this never falls under that rate. The size depends
    on the address paid: without one yet, a P2WPKH address (22 bytes of script); a P2WSH or Taproot address is 12 more.
    SegWit: 1,061 vB with 9 positions and 1,077 with 8, to P2WPKH. Legacy: 1,748 to 1,754."""
    spk = payout_script(to) if to else bytes(22)
    lk = lock_of(mode, level)
    return lk.spend_vsize(spk) if mode == 'segwit' else lk.spend_size(spk)


# ---------------------------------------------------------------- the time to sign
def build_name():
    return os.path.basename(solver.default_solver() or '')


def hardware_choices():
    """[(key, label)]: this machine first, then every machine measured in qsb2/estimates.py."""
    mode = STATE['mode']
    here = f'This machine, measured ({MEASURED[mode]["build"]})' if mode in MEASURED else 'This machine, not measured yet'
    return [('auto', here)] + [(k, f'{h["name"]}, {h["build"]}') for k, h in estimates.HARDWARE.items()]


def rates_of(key, mode):
    """(rates, where they come from) for a hardware choice, or (None, why) when there are none yet."""
    if key == 'auto':
        if mode in MEASURED: return MEASURED[mode]['rates'], f'measured here with {MEASURED[mode]["build"]}'
        hw = BUILD_HARDWARE.get(build_name())
        if not hw: return None, 'no rates for this machine yet: measure them below'
        h = estimates.HARDWARE[hw]
        return h['p2wsh' if mode == 'segwit' else 'legacy'], f'not measured yet, so the rates of {h["name"]}, {h["build"]}, stand in'
    h = estimates.HARDWARE[key]
    return h['p2wsh' if mode == 'segwit' else 'legacy'], f'measured on {h["name"]}, {h["build"]}'


def estimates_table(mode):
    """Every level of the mode: its forger's bound, the signer's expected tries, and the time on each hardware."""
    cols = [(k, lbl) for k, lbl in hardware_choices()]
    rows = []
    for b in LEVELS[mode]:
        lk = lock_of(mode, b)
        tries = lk.owner_tries() if mode == 'segwit' else sum(lk.figures()['tries'])
        cells = {}
        for k, _ in cols:
            r, _src = rates_of(k, mode)
            cells[k] = None if r is None else estimates.seconds(mode, lk, r)
        rows.append(dict(level=b, log2_tries=round(math.log2(tries), 2), seconds=cells,
                         when={k: (estimates.when(s) if s is not None else '') for k, s in cells.items()}))
    short = lambda k: 'This machine' if k == 'auto' else estimates.HARDWARE[k]['name']    # the select carries the build
    return dict(columns=[dict(key=k, label=short(k)) for k, _ in cols], rows=rows)


def estimate_now():
    r, src = rates_of(STATE['hardware'], STATE['mode'])
    if r is None: return dict(text=src, seconds=None)
    s = estimates.seconds(STATE['mode'], lock_of(STATE['mode'], STATE['level']), r)
    return dict(seconds=s, when=estimates.when(s), source=src,
                text=(f'Under a second' if s < 1 else f'About {estimates.when(s)}') + f' expected at level {STATE["level"]}, {src}.')


RATE_LINE = re.compile(r'^\s+(nonce|subset [123])\s+([\d,]+) tries a second(?: on one process,\s+([\d,]+) on \d+)?')
P2WSH_RATE_LINE = re.compile(r'^\s+([\d,]+) tries a second \(')


def measure_args(mode):
    """The command that measures this machine for the mode, for about MEASURE_SECONDS."""
    s = solver.default_solver()
    if mode == 'segwit':
        if not s: raise ValueError('SegWit PQSB needs the solver: run solver/build.sh')
        return ['p2wsh', 'rate', '--seconds', MEASURE_SECONDS]
    return ['legacy', 'rate', '--seconds', MEASURE_SECONDS] + (['--solver', s] if s else [])


def api_measure(b):
    """This machine's rates for the current mode: the search the spend will use (the solver built in solver/, or Python
    for Legacy PQSB when no solver is built) run for about MEASURE_SECONDS. The estimates then use these rates, and the
    hardware is set to this machine."""
    mode = STATE['mode']
    args, s = measure_args(mode), solver.default_solver()
    build = os.path.basename(s) if s else 'Python on every core'

    def done(code, out):
        if code != 0: return
        if mode == 'segwit':
            got = [float(m.group(1).replace(',', '')) for m in map(P2WSH_RATE_LINE.match, out) if m]
            if got: MEASURED[mode] = dict(rates=got[0], build=build)
        else:
            got = {m.group(1): float((m.group(3) or m.group(2)).replace(',', '')) for m in map(RATE_LINE.match, out) if m}
            if len(got) == 4: MEASURED[mode] = dict(rates=[got[k] for k in ('nonce', 'subset 1', 'subset 2', 'subset 3')], build=build)
        if mode in MEASURED and STATE['mode'] == mode: STATE['hardware'] = 'auto'
    return run_job('measure', args, done=done)


# ---------------------------------------------------------------- the commands, one at a time
NOISE = re.compile(r'that does not pass in Python: skipped|^fundtx writes an unsigned funding transaction|'
                   r'^The output to fund is the whole script as a bare scriptPubKey')   # lines of the tools that say nothing here


def short(line):
    """A line of output for the screen: a long run of hex cut to its start, everything else whole."""
    return re.sub(r'[0-9a-fA-F]{200,}', lambda m: f'{m.group()[:64]}... ({len(m.group()):,} hex characters)', line)


def run_job(kind, args, env_extra=None, done=None):
    """Runs python3 -m qsb2 ARGS in the repository, and keeps what it prints. done(code, stdout) runs at the end."""
    with JOB_LOCK:
        if JOB['running']: return 'another step is still running'
        JOB.update(kind=kind, running=True, code=None, log=[], started=time.time(), ended=None)
    env = dict(os.environ, **(env_extra or {}))
    cmd = [sys.executable, '-u', '-m', 'qsb2'] + [str(a) for a in args]
    JOB['log'].append('$ ' + ' '.join(['python3 -m qsb2'] + [str(a) for a in args]))

    def work():
        out = []
        try:
            p = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

            def pump(stream, keep):
                for line in stream:
                    line = line.rstrip('\n')
                    if keep: out.append(line)
                    if not NOISE.search(line): JOB['log'].append(short(line))
            t = threading.Thread(target=pump, args=(p.stderr, False)); t.start()
            pump(p.stdout, True); t.join()
            code = p.wait()
            if done: done(code, out)
        except Exception as e:                       # noqa: BLE001
            JOB['log'].append(f'error: {e}'); code = -1
        with JOB_LOCK:
            JOB.update(running=False, code=code, ended=time.time())
    threading.Thread(target=work, daemon=True).start()
    return None


# ---------------------------------------------------------------- what the page asks for
HEX = re.compile(r'^[0-9a-fA-F]+$')
TXID = re.compile(r'^[0-9a-fA-F]{64}$')
COIN = re.compile(r'^[0-9a-fA-F]{64}:\d{1,6}$')
ADDRESS = re.compile(r'^[A-Za-z0-9]{14,90}$')


class FieldError(ValueError):
    """What to fix in one field: the page shows it at that field, the command line prints it and asks again."""
    def __init__(self, field, text):
        super().__init__(text); self.field = field


def amount(v, name, field='sats'):
    if not str(v).isdigit() or int(v) <= 0: raise FieldError(field, f'Enter the {name} in sats, a whole number above 0.')
    return int(v)


def rate(v, name, field='fee_rate'):
    try: r = float(v)
    except (TypeError, ValueError): r = 0
    if not 0 < r <= 10_000: raise FieldError(field, f'Enter the {name} rate in sat/vB, a number above 0.')
    return r


def pay_to(v):
    """The address to pay, as typed: an address by its looks, of the vault's network (payout_script)."""
    to = str(v or '').strip()
    if not to: raise FieldError('to', 'Enter the address to pay: an address of yours.')
    if not ADDRESS.match(to): raise FieldError('to', 'That is not an address. Enter the address to pay: an address of yours.')
    payout_script(to)
    return to


def folder_kind():
    """(mode, level) of the vault in the folder, or None."""
    k = kind_at(STATE['folder'])
    return (k[0], k[1]) if k else None


def kind_at(folder):
    """(mode, level, network) of the vault in a folder, or None. Files written before the network was kept say only the
    mode and the level: the network is then the one of its addresses."""
    try:
        with open(os.path.join(folder, FILES['kind'])) as f: k = f.read().split()
    except OSError:
        return None
    if len(k) < 2: return None
    if len(k) > 2: return k[0], k[1], k[2]
    addrs = ''
    for n in ('address', 'deposit'):
        try:
            with open(os.path.join(folder, FILES[n])) as f: addrs += f.read()
        except OSError:
            pass
    return k[0], k[1], 'regtest' if addrs.strip().startswith('bcrt') else 'main'


def vaults():
    """Every vault in the vaults folder (and the folder itself, as the page once kept one there): its name, mode, level,
    network, where it stands, and the sats it holds when the funding says."""
    home, out = STATE['home'], []
    try: names = sorted(n for n in os.listdir(home) if os.path.isdir(os.path.join(home, n)))
    except OSError: names = []
    for name, d in [('.', home)] + [(n, os.path.join(home, n)) for n in names]:
        k = kind_at(d)
        if not k: continue
        has = lambda n: os.path.exists(os.path.join(d, FILES[n]))                      # noqa: E731
        sats = None
        try:
            with open(os.path.join(d, FILES['outpoint'])) as f: sats = int(f.read().split()[1])
        except (OSError, IndexError, ValueError):
            try:
                with open(os.path.join(d, FILES['funding'])) as f: sats = txm.parse_tx(bytes.fromhex(f.read().strip())).outputs[0][0]
            except Exception:                                                         # noqa: BLE001
                pass
        out.append(dict(name=name, path=d, mode=k[0], level=k[1], network=k[2], sats=sats,
                        status='spent' if has('mined') else 'spend built' if has('spend') else 'funded' if has('funding') else 'secrets set up',
                        mtime=os.path.getmtime(os.path.join(d, FILES['kind']))))
    return out


def next_vault():
    """The folder of a new vault: vault-01, vault-02, ... in the vaults folder, the first not taken."""
    n = 1
    while os.path.exists(os.path.join(STATE['home'], f'vault-{n:02d}')): n += 1
    return os.path.join(STATE['home'], f'vault-{n:02d}')


def api_vault(b):
    """Opens a vault of the list, with its mode, level and network; or, with new, a new vault's folder (made when its
    secrets are set up)."""
    if JOB['running']: raise ValueError('a step is still running: wait for it before changing vaults')
    if b.get('new'):
        STATE['folder'] = next_vault(); return {'folder': STATE['folder']}
    v = next((x for x in vaults() if x['name'] == str(b.get('name'))), None)
    if not v: raise ValueError('no such vault in the vaults folder')
    STATE.update(folder=v['path'], mode=v['mode'], level=v['level'], network=v['network'])
    return {'folder': v['path']}


def saved():
    """What the tool keeps between runs, in SETTINGS: the Bitcoin Core folder of the regtest node."""
    if not SETTINGS: return {}
    try:
        with open(SETTINGS) as f: d = json.load(f)
    except (OSError, ValueError): return {}
    return d if isinstance(d, dict) else {}


def remember(**kw):
    """Keeps these for the next run. A file that cannot be written is no error: the next run asks again."""
    d = saved()
    if not SETTINGS or all(d.get(k) == v for k, v in kw.items()): return
    d.update(kw)
    try:
        os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
        with open(SETTINGS + '.tmp', 'w') as f: json.dump(d, f, indent=1)
        os.replace(SETTINGS + '.tmp', SETTINGS)
    except OSError: pass


def open_latest():
    """At start: the latest vault not yet spent, or a new vault."""
    open_ = [v for v in vaults() if v['status'] != 'spent']
    if open_:
        v = max(open_, key=lambda x: x['mtime'])
        STATE.update(folder=v['path'], mode=v['mode'], level=v['level'], network=v['network'])
    else:
        STATE['folder'] = next_vault()


def api_settings(b):
    if b.get('home'):
        home = os.path.abspath(os.path.expanduser(str(b['home'])))
        if home != STATE['home']:
            STATE['home'] = home; STATE['folder'] = next_vault()
    folder = os.path.abspath(os.path.expanduser(str(b.get('folder') or STATE['folder'])))
    mode = b.get('mode', STATE['mode'])
    if mode not in MODES: raise ValueError('mode: legacy or segwit')
    if b.get('network') not in NETWORKS: raise ValueError('network: main or regtest')
    level = str(b.get('level'))
    if level not in LEVELS[mode]: raise ValueError(f'level: one of {", ".join(LEVELS[mode])}')
    hw = str(b.get('hardware') or 'auto')
    if hw != 'auto' and hw not in estimates.HARDWARE: raise ValueError('hardware: one of the list')
    old = STATE['folder']; STATE['folder'] = folder
    k = kind_at(folder)
    if k and k != (mode, level, b['network']):
        STATE['folder'] = old
        raise ValueError(f'this vault is {k[0]} PQSB at level {k[1]} on {k[2]}: its settings are fixed once its secrets are '
                         'set up. Start a new vault to change them.')
    STATE.update(network=b['network'], mode=mode, level=level, hardware=hw,
                 bitcoin_bin=os.path.expanduser(str(b.get('bitcoin_bin') or '').strip()))
    if 'bitcoin_bin' in b: remember(bitcoin_bin=STATE['bitcoin_bin'])


def api_new(b):
    if os.path.exists(path('lock')): raise ValueError('this vault has its secrets already: start a new vault for another payment')
    os.makedirs(STATE['folder'], exist_ok=True)
    mode, level = STATE['mode'], STATE['level']

    def done(code, out):
        if code != 0: return
        write_file('kind', f'{mode} {level} {STATE["network"]}')
        if mode == 'segwit':                                    # p2wsh new prints the address to fund
            addr = next((l.split(':', 1)[1].strip() for l in out if l.startswith('fund once:')), '')
            if ADDRESS.match(addr): write_file('address', addr)
    if mode == 'segwit':
        return run_job('new', ['p2wsh', 'new', path('lock'), '--level', level, '--network', STATE['network']], done=done)
    return run_job('new', ['legacy', 'new', path('lock'), '--level', level, '--network', STATE['network']], done=done)


def api_deposit(b):
    """Legacy: the deposit address of this folder's lock, made once, with its key in DEPOSIT.key.json (mode 600)."""
    if STATE['mode'] != 'legacy': raise ValueError('SegWit PQSB has no deposit address: pay the vault\'s own address')
    if not os.path.exists(path('lock')): raise ValueError('set up the secrets first')
    if os.path.exists(path('deposit_key')): return {'address': read_text('deposit')}
    key = 1 + secrets.randbelow(ecc.N - 1)
    addr = txm.segwit_address(STATE['network'], 0, hash160(ecc.compress(ecc.mul(key))))
    write_file('deposit_key', json.dumps({'network': STATE['network'], 'key': '%064x' % key, 'address': addr}), 0o600, new=True)
    write_file('deposit', addr)
    return {'address': addr}


def _parse(raw, txid=None):
    if not raw: raise FieldError('hex', 'Paste the raw transaction, as hex.')
    if not HEX.match(raw) or len(raw) % 2: raise FieldError('hex', 'That is not hex. Paste the raw transaction, as hex.')
    try: t = txm.parse_tx(bytes.fromhex(raw))
    except Exception: raise FieldError('hex', 'That hex is not a transaction.')    # noqa: BLE001
    if txid and t.txid() != txid.lower(): raise FieldError('hex', 'That transaction is not the one of this txid.')
    return t


def _paying(t, addr, what):
    """(vout, sats) of the one output of t that pays addr."""
    spk = txm.script_of_address(addr, STATE['network'])
    outs = [(i, v) for i, (v, s) in enumerate(t.outputs) if s == spk]
    if not outs: raise FieldError('hex', f'This transaction pays nothing to {what}. Is it the right payment?')
    if len(outs) > 1: raise FieldError('hex', f'This transaction pays {what} more than once: a vault takes one payment.')
    return outs[0]


def not_spent():
    if read_text('spend'): raise ValueError('this vault\'s spend is built already: start a new vault for another payment')


def legacy_lock_out(raw):
    """(txid, vout) of the output of the funding transaction raw that pays this folder's Legacy lock."""
    t = _parse(raw)
    with open(path('lock')) as f: script = legacy_four.from_json(json.load(f)).script
    outs = [i for i, (_, s) in enumerate(t.outputs) if s == script]
    if not outs: raise ValueError('this transaction pays nothing to the vault\'s lock')
    return t.txid(), outs[0]


def api_fetch(b):
    """The payment's transaction from mempool.space, by its txid: the one call to the network, and only on request."""
    txid = str(b.get('txid', '')).strip().lower()
    if not txid: raise FieldError('txid', 'Enter your payment\'s txid: your wallet shows it once the payment is sent.')
    if not TXID.match(txid): raise FieldError('txid', 'That is not a txid: a txid is 64 hex characters.')
    if STATE['network'] != 'main': raise ValueError('Fetch reads mainnet only: paste the transaction instead')
    req = urllib.request.Request(FETCH.format(txid), headers={'User-Agent': 'pqsb-app'})
    try:
        with urllib.request.urlopen(req, timeout=20) as f: raw = f.read().decode().strip()
    except urllib.error.HTTPError as e:
        if e.code == 404: raise FieldError('txid', 'mempool.space does not know this txid. Check it, wait a moment if the '
                                                   'payment was just sent, or paste the raw transaction instead.')
        raise ValueError(f'mempool.space did not answer with it: {e}')
    except Exception as e:                                                          # noqa: BLE001
        raise ValueError(f'mempool.space did not answer with it: {e}')
    _parse(raw, txid)
    return {'hex': raw}


def tx_status(txid):
    """Mainnet: whether a transaction is mined, asked of mempool.space by its txid, and only on request. state is mined
    (with the block's height), mempool (seen, not mined), unseen (not known there: a nonstandard transaction shows only
    once it is mined) or unknown (no answer, with why)."""
    def ask(url):
        with urllib.request.urlopen(urllib.request.Request(url.format(txid), headers={'User-Agent': 'pqsb-app'}), timeout=20) as f:
            return f.read()
    try:
        d = json.loads(ask(STATUS))
        if isinstance(d, dict) and d.get('confirmed'): return dict(txid=txid, state='mined', height=d.get('block_height'))
        try: ask(FETCH)                         # its status reads unconfirmed for a transaction it has never seen, too
        except urllib.error.HTTPError as e:
            if e.code == 404: return dict(txid=txid, state='unseen')
            raise
        return dict(txid=txid, state='mempool')
    except urllib.error.HTTPError as e:
        return dict(txid=txid, state='unknown', why=f'mempool.space answered HTTP {e.code}')
    except Exception as e:                                                          # noqa: BLE001
        return dict(txid=txid, state='unknown', why=f'mempool.space did not answer: {e}')


def api_funding_status(b):
    """Mainnet: whether the vault's funding is mined (tx_status)."""
    if STATE['network'] != 'main': raise ValueError('the check reads mainnet only')
    raw = read_text('funding')
    if not raw: raise ValueError('this vault has no funding yet')
    return tx_status(read_text('outpoint').split(':')[0] if STATE['mode'] == 'segwit' else _parse(raw).txid())


def api_spend_status(b):
    """Mainnet: whether the vault's spend is mined (tx_status). Once it is, the vault keeps that: it is spent."""
    if STATE['network'] != 'main': raise ValueError('the check reads mainnet only')
    raw = read_text('spend')
    if not raw: raise ValueError('this vault has no spend yet')
    r = tx_status(_parse(raw).txid())
    if r['state'] == 'mined': write_file('mined', f'{r["txid"]} {r.get("height") or "?"}')
    return r


def spend_mined():
    """dict(txid, height) once the vault's spend is known to be mined, else None. Known from the file the regtest node's
    mining or the mainnet check wrote; without it, the regtest node is asked for the spend's coin, and the file written."""
    got = read_text('mined').split()
    if got: return dict(txid=got[0], height=int(got[1]) if len(got) > 1 and got[1].isdigit() else None)
    raw = read_text('spend')
    if not (raw and NODE and STATE['network'] == 'regtest'): return None
    try:
        txid = txm.parse_tx(bytes.fromhex(raw)).txid()
        coin = NODE.call('gettxout', txid, 0, False)
        if coin is None: return None
        height = NODE.call('getblockcount') - coin['confirmations'] + 1
    except Exception:                                                              # noqa: BLE001
        return None
    write_file('mined', f'{txid} {height}')
    return dict(txid=txid, height=height)


def api_lock_paid(b):
    """SegWit: the payment to the lock's own address is the funding. Keeps it, and its output and amount for the spend."""
    if STATE['mode'] != 'segwit': raise ValueError('Legacy PQSB is funded through its deposit address')
    addr = read_text('address')
    if not addr: raise ValueError('set up the secrets first')
    not_spent()
    raw = str(b.get('hex', '')).strip()
    t = _parse(raw, str(b.get('txid', '')).strip().lower() or None)
    vout, sats = _paying(t, addr, 'the vault\'s address')
    write_file('funding', raw); write_file('outpoint', f'{t.txid()}:{vout} {sats}')
    return {'outpoint': f'{t.txid()}:{vout}', 'sats': sats}


def api_deposit_paid(b):
    """Legacy: the funding transaction from the payment to the deposit address: all of it to the lock, less the fee,
    signed with the deposit key by legacy fundtx, which checks the coin against the payment and runs the consensus
    library."""
    if not os.path.exists(path('deposit_key')): raise ValueError('make the deposit address first')
    not_spent()
    raw = str(b.get('hex', '')).strip()
    t = _parse(raw, str(b.get('txid', '')).strip().lower() or None)
    fee = math.ceil(rate(b.get('fee_rate'), 'fee') * funding_vbytes(STATE['level']))
    vout, sats = _paying(t, read_text('deposit'), 'the deposit address')
    value = sats - fee
    if value < 10_000: raise ValueError(f'The payment of {sats:,} sats leaves {value:,} after a fee of {fee:,}: too little to put in the vault, which must hold at least 10,000 sats.')
    write_file('prev', raw)
    args = ['legacy', 'fundtx', path('lock'), '--input', f'{t.txid()}:{vout}', '--input-sats', sats, '--value', value,
            '--change', read_text('deposit'), '--fee', fee, '--key', path('deposit_key'), '--prev', path('prev')]

    def done(code, out):
        line = out[0].strip() if out else ''
        if code == 0 and HEX.match(line):
            write_file('funding', line); JOB['log'].append(f'wrote {path("funding")}')
    return run_job('fundtx', args, done=done)


def api_fundtx(b):
    """Legacy, advanced: the funding transaction from any coin, unsigned for your wallet, or signed with a key file."""
    if STATE['mode'] != 'legacy': raise ValueError('SegWit PQSB: pay the vault\'s address from your wallet')
    if not os.path.exists(path('lock')): raise ValueError('set up the secrets first')
    not_spent()
    coin = str(b.get('coin', '')).strip()
    if not COIN.match(coin): raise FieldError('coin', 'Enter the coin that pays for the funding, as TXID:OUTPUT.')
    sats, value, fee = (amount(b.get('coin_sats'), 'coin\'s amount', 'coin_sats'), amount(b.get('value'), 'amount for the vault', 'value'),
                        amount(b.get('fee'), 'fee', 'fee'))
    change = str(b.get('change', '')).strip()
    if not ADDRESS.match(change): raise FieldError('change', 'Enter a change address: an address of yours.')
    if value + fee > sats: raise FieldError('value', 'The coin does not cover the amount and the fee.')
    args = ['legacy', 'fundtx', path('lock'), '--input', coin, '--input-sats', sats, '--value', value, '--change', change,
            '--fee', fee]
    key = os.path.expanduser(str(b.get('key_path') or '').strip())
    if key:
        if not os.path.isfile(key): raise FieldError('key_path', 'There is no file at this path.')
        prev = str(b.get('prev_hex', '')).strip()
        if not HEX.match(prev) or len(prev) % 2: raise FieldError('prev_hex', 'Paste the transaction that paid the coin, as hex: it is needed with a key file.')
        write_file('prev', prev)
        args += ['--key', key, '--prev', path('prev')]

    def done(code, out):
        raw = out[0].strip() if out else ''
        if code == 0 and HEX.match(raw):
            write_file('funding' if key else 'unsigned', raw)
            JOB['log'].append(f'wrote {path("funding" if key else "unsigned")}')
    return run_job('fundtx', args, done=done)


def api_funding(b):
    """Legacy: the funding transaction signed in your wallet. It must pay the vault's lock."""
    if STATE['mode'] != 'legacy': raise ValueError('SegWit PQSB: pay the vault\'s address from your wallet')
    if not os.path.exists(path('lock')): raise ValueError('set up the secrets first')
    not_spent()
    raw = str(b.get('hex', '')).strip()
    if not HEX.match(raw) or len(raw) % 2: raise FieldError('hex', 'Paste the signed funding transaction, as hex.')
    try: legacy_lock_out(raw)
    except ValueError as e: raise FieldError('hex', str(e)[0].upper() + str(e)[1:] + '.')
    write_file('funding', raw)


RELAY_FLOOR = 'The fee must be at least 1 sat/vB for SegWit PQSB. Many nodes relay nothing below that, and a vault is spent once.'


def api_spend_size(b):
    """The spend's virtual bytes when it pays this address, for the fee shown beside the rate."""
    return {'vbytes': spend_vbytes(STATE['mode'], STATE['level'], pay_to(b.get('to')))}


def api_spend(b):
    if not os.path.exists(path('lock')): raise ValueError('set up the secrets first')
    if not read_text('funding'): raise ValueError('the funding transaction comes first (step 2)')
    to = pay_to(b.get('to'))
    r = rate(b.get('fee_rate'), 'fee')
    if STATE['mode'] == 'segwit' and r < 1: raise FieldError('fee_rate', RELAY_FLOOR)
    fee = math.ceil(r * spend_vbytes(STATE['mode'], STATE['level'], to))
    if STATE['mode'] == 'segwit':
        op, sats = read_text('outpoint').split()
        if int(sats) - fee < 330: raise FieldError('fee_rate', f'The vault holds {int(sats):,} sats: a fee of {fee:,} leaves too little to pay out.')
        return run_job('spend', ['p2wsh', 'spend', path('lock'), '--outpoint', op, '--amount', sats, '--to', to,
                                 '--fee', fee, '--funding', path('funding')])
    return run_job('spend', ['legacy', 'spend', path('lock'), '--funding', path('funding'), '--to', to, '--fee', fee])


# ---------------------------------------------------------------- the page's own regtest node
class RegtestNode(check.Node):
    """A regtest node with a funded wallet, its chain and wallet kept in the vaults folder (.regtest-node), so that a
    regtest vault funded today can still be spent after the page restarts. It runs while the page runs.
    The page and the CLI share it: when the node of this vaults folder already runs, started by the other one, this
    uses it and leaves it running (owned is False); the one that started it stops it."""
    PORT = 18781

    def __init__(self, bin_dir, datadir):                                # noqa: super().__init__ makes a throwaway node
        os.makedirs(datadir, exist_ok=True)
        self.dir, self.port, self.wallet, self.proc, self.owned = datadir, self.PORT, None, None, False
        cookie = os.path.join(datadir, 'regtest', '.cookie')
        if self._answers(cookie):                                        # this folder's node, started by the page or CLI
            self._wallet(); return
        if self._port_taken():
            raise ValueError(f'another regtest node, of another vaults folder, holds port {self.PORT}: stop it first, '
                             'or pay and mine by hand')
        self.owned = True
        self.proc = subprocess.Popen([os.path.join(bin_dir, 'bitcoind'), '-regtest', f'-datadir={datadir}', f'-rpcport={self.PORT}',
                                      '-listen=0', '-server=1', '-fallbackfee=0.0002', '-printtoconsole=0'],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(240):
            if self.proc.poll() is not None: raise ValueError('bitcoind stopped at once: is another node using this folder or port?')
            if self._answers(cookie): break
            time.sleep(0.25)
        else:
            self.stop(); raise ValueError('bitcoind did not start')
        self._wallet()

    def _answers(self, cookie):
        """Whether the node of this folder answers on the port, with the cookie it wrote."""
        if not os.path.exists(cookie): return False
        try:
            with open(cookie, 'rb') as f: self.auth = base64.b64encode(f.read()).decode()
            self.call('getblockcount'); return True
        except Exception:                                                          # noqa: BLE001
            return False

    def _port_taken(self):
        import socket
        with socket.socket() as c:
            c.settimeout(1)
            return c.connect_ex(('127.0.0.1', self.PORT)) == 0

    def _wallet(self):
        if 'pqsb' not in self.call('listwallets'):
            try: self.call('loadwallet', 'pqsb')
            except RuntimeError: self.call('createwallet', 'pqsb')
        self.wallet = 'pqsb'
        self.addr = self.call('getnewaddress')
        if self.call('getbalance') < 1: self.call('generatetoaddress', 101, self.addr)

    def alive(self):
        try: self.call('getblockcount'); return True
        except OSError: return False

    def stop(self):                                                        # keeps the chain and the wallet
        if not self.owned: return                                          # the page or the CLI that started it stops it
        try: self.call('stop')
        except Exception: pass                                                     # noqa: BLE001
        try: self.proc.wait(timeout=30)
        except Exception: self.proc.kill()                                         # noqa: BLE001


NODE = None


def stop_node():
    global NODE
    if NODE: NODE.stop(); NODE = None


atexit.register(stop_node)


def node_log(lines):
    """What the node did, in the output panel."""
    with JOB_LOCK:
        if JOB['running']: return
        JOB.update(kind='regtest node', running=False, code=0, log=list(lines), started=time.time(), ended=time.time())


def need_node():
    if STATE['network'] != 'regtest': raise ValueError('the regtest node works on regtest only')
    if not NODE: raise ValueError('start the regtest node first')


def api_node(b):
    """Starts or stops the page's regtest node."""
    global NODE
    if b.get('stop'):
        stop_node(); node_log(['regtest node stopped; its chain and wallet are kept for next time']); return
    if STATE['network'] != 'regtest': raise ValueError('the regtest node works on regtest only')
    if NODE: return
    bin_dir = STATE['bitcoin_bin']
    if not bin_dir or not os.path.exists(os.path.join(bin_dir, 'bitcoind')):
        raise ValueError('the regtest node needs Bitcoin Core: set the folder that holds bitcoind')
    NODE = RegtestNode(bin_dir, os.path.join(STATE['home'], '.regtest-node'))
    node_log([f'regtest node {"started" if NODE.owned else "already running (the CLI started it), used as it is"}: '
              f'block {NODE.call("getblockcount")}, wallet {NODE.call("getbalance"):,.8f} BTC',
              f'its chain and wallet are kept in {NODE.dir}'])


def api_node_pay(b):
    """Pays the vault from the node's wallet and mines the payment: for SegWit the payment is the funding; for Legacy it
    pays the deposit address, and legacy fundtx builds the funding from it."""
    need_node()
    sats = amount(b.get('sats'), 'amount')
    if not os.path.exists(path('lock')): raise ValueError('set up the secrets first')
    if read_text('funding'): raise ValueError('this vault is funded already')
    if STATE['mode'] == 'legacy' and not read_text('deposit'): api_deposit({})
    to = read_text('address') if STATE['mode'] == 'segwit' else read_text('deposit')
    txid = NODE.call('sendtoaddress', to, round(sats / 1e8, 8)); NODE.call('generatetoaddress', 1, NODE.addr)
    raw = NODE.call('gettransaction', txid)['hex']
    if STATE['mode'] == 'segwit':
        got = api_lock_paid({'txid': txid, 'hex': raw})
        node_log([f'paid {sats:,} sats from the regtest wallet to the vault: {txid}', f'mined in block {NODE.call("getblockcount")}',
                  f'funding taken: {got["outpoint"]}'])
        return got
    return api_deposit_paid({'txid': txid, 'hex': raw, 'fee_rate': b.get('fee_rate') or 2})


def legacy_mined():
    """Legacy, on the regtest node: whether the vault's funding is in the chain with its coin unspent, and whether its
    spend is."""
    fid, vout = legacy_lock_out(read_text('funding'))
    funded = NODE.call('gettxout', fid, vout, False) is not None
    spend = read_text('spend')
    return funded, bool(spend) and NODE.call('gettxout', txm.parse_tx(bytes.fromhex(spend)).txid(), 0, False) is not None


def funding_mined():
    """For the page: whether the regtest node has mined this Legacy vault's funding."""
    if not (NODE and STATE['mode'] == 'legacy' and read_text('funding')): return False
    try: return any(legacy_mined())
    except Exception: return False                                                 # noqa: BLE001


def api_node_mine(b):
    """Mines the vault's funding (Legacy) or spend in a block of the node: a SegWit spend goes through its mempool; the
    nonstandard Legacy transactions go straight into a block. With if_needed, a funding that is mined already is no
    error."""
    need_node()
    what = b.get('what')
    if what not in ('funding', 'spend'): raise ValueError('mine: the funding or the spend')
    raw = read_text(what)
    if not raw: raise ValueError(f'no {what} transaction in this vault yet')
    txid = txm.parse_tx(bytes.fromhex(raw)).txid()
    if what == 'spend' and STATE['mode'] == 'segwit':
        NODE.call('sendrawtransaction', raw); NODE.call('generatetoaddress', 1, NODE.addr)
        how = 'accepted by the mempool under the default relay rules, then mined'
    else:
        block, how = [raw], 'mined straight into a block (nonstandard)'
        funded, spent = legacy_mined()
        if what == 'funding' and (funded or spent) and b.get('if_needed'): return {'txid': txid, 'mined': False}
        if what == 'funding' and (funded or spent):
            raise ValueError('the funding is mined already' + (', and its spend too' if spent else ': go on to the spend'))
        if what == 'spend' and spent: raise ValueError('this spend is mined already')
        if what == 'spend' and not funded:
            block, how = [read_text('funding'), raw], 'mined straight into a block with its funding, which was not mined yet (nonstandard)'
        NODE.call('generateblock', NODE.addr, block)
    conf, height = NODE.call('getrawtransaction', txid, True, NODE.call('getbestblockhash')).get('confirmations'), NODE.call('getblockcount')
    if what == 'spend': write_file('mined', f'{txid} {height}')
    node_log([f'{what} {txid}', f'{how}: block {height}, {conf} confirmation'])
    return {'txid': txid, 'height': height}


def node_state():
    global NODE
    if NODE and not NODE.owned and not NODE.alive(): NODE = None       # its owner, the CLI, stopped it
    if not NODE: return None
    try: return dict(height=NODE.call('getblockcount'), balance=NODE.call('getbalance'), address=NODE.addr)
    except Exception: return dict(height=None, balance=None, address=None)                       # noqa: BLE001


def state():
    mode, level = STATE['mode'], STATE['level']
    job = dict(kind=JOB['kind'], running=JOB['running'], code=JOB['code'], log=JOB['log'][-400:],     # first: the files
               seconds=round((JOB['ended'] or time.time()) - JOB['started'], 1) if JOB['started'] else None)  # below are newer
    home = STATE['home']
    name = os.path.relpath(STATE['folder'], home) if STATE['folder'].startswith(home) else STATE['folder']
    return dict(settings=STATE, levels=LEVELS, default_level=DEFAULT_LEVEL, files={k: os.path.exists(path(k)) for k in FILES},
                vaults=vaults(), vault=name,
                folder_kind=folder_kind(), address=read_text('address'), deposit=read_text('deposit'),
                outpoint=read_text('outpoint'), unsigned=read_text('unsigned'), funding=read_text('funding'),
                spend=read_text('spend'), funding_mined=funding_mined(), spend_mined=spend_mined(),
                machine=rates_of('auto', mode)[1], push_pages=PUSH_PAGES,
                vbytes=dict(funding=funding_vbytes(level) if mode == 'legacy' else None, spend=spend_vbytes(mode, level)),
                solver=build_name() or 'none built' + (': Python on every core' if mode == 'legacy' else ''),
                verifier=os.path.exists(check.VERIFIER),
                hardware=[dict(key=k, label=lbl) for k, lbl in hardware_choices()],
                estimate=estimate_now(), table=estimates_table(mode), node=node_state(), job=job,
                explorer=dict(url=STATE['explorer'], **vault_txids()))


# ---------------------------------------------------------------- the Explorer tab
def _index_is_url(src):
    return src.startswith(('https://', 'http://127.0.0.1', 'http://localhost'))


def explorer_index():
    """(the explorer's index as bytes, a note or None), from the address or file in the settings. A URL is asked with the
    ETag and date of the copy kept, so an index that has not changed costs its server a 304 and no download. When the
    address does not answer, the copy kept is shown with a note; with no copy, ValueError says why."""
    src = STATE['explorer']
    if not _index_is_url(src):
        try:
            with open(os.path.expanduser(src), 'rb') as f: body = f.read(INDEX_MAX + 1)
        except OSError as e:
            raise ValueError(f'cannot read {src}: {e.strerror}')
        if len(body) > INDEX_MAX: raise ValueError(f'{src} is over {INDEX_MAX >> 20} MB: not an index')
        return body, None
    with _INDEX_LOCK:
        kept = _INDEX if _INDEX['src'] == src else None
        hdr = {'User-Agent': 'pqsb-app', 'Accept': 'application/json'}
        if kept and kept['etag']: hdr['If-None-Match'] = kept['etag']
        if kept and kept['modified']: hdr['If-Modified-Since'] = kept['modified']
        try:
            with urllib.request.urlopen(urllib.request.Request(src, headers=hdr), timeout=20) as r:
                body = r.read(INDEX_MAX + 1)
                if len(body) > INDEX_MAX: raise ValueError(f'the answer is over {INDEX_MAX >> 20} MB: not an index')
                _INDEX.update(src=src, body=body, etag=r.headers.get('ETag'), modified=r.headers.get('Last-Modified'), at=time.time())
                return body, None
        except urllib.error.HTTPError as e:
            if e.code == 304 and kept: kept['at'] = time.time(); return kept['body'], None
            why = f'it answered HTTP {e.code}'
        except (urllib.error.URLError, OSError) as e:
            why = f'no answer ({getattr(e, "reason", e)})'
        if kept: return kept['body'], f'Could not refresh the index from {src}: {why}. Showing the copy from {round((time.time() - kept["at"]) / 60)} min ago.'
        raise ValueError(f'could not get the index from {src}: {why}')


def explorer_page():
    """The explorer page (explorer/index.html, the same file as the website) with the index written into it, so the page
    needs no request of its own."""
    with open(EXPLORER_PAGE, encoding='utf-8') as f: page = f.read()
    try:
        body, note = explorer_index()
        data = json.loads(body)
        if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('entries'), list):
            raise ValueError('the file there is not an explorer index (python3 -m qsb2 scan writes one)')
        if note: data['load_note'] = note
        data['embedded'] = True                    # the page drops its own title and footer inside the tab
    except (ValueError, UnicodeDecodeError) as e:
        data = dict(version=1, chain='main', tip=None, updated=None, entries=[], mempool=[], layouts={}, load_error=str(e), embedded=True)
    tag = '<script id="data" type="application/json">' + json.dumps(data).replace('</', '<\\/') + '</script>\n'
    at = page.index("<script>\n'use strict';")
    return page[:at] + tag + page[at:]


def api_explorer(b):
    """Where the Explorer tab gets its index: an https:// address, or an index.json on this computer."""
    src = str(b.get('url', '')).strip()
    if not src: raise ValueError('give the address of index.json, or a file on this computer')
    if src.startswith('http://') and not _index_is_url(src): raise ValueError('use an https:// address (http only for this computer)')
    if not _index_is_url(src):
        full = os.path.expanduser(src)
        if not os.path.isfile(full): raise ValueError(f'no file at {src}')
        src = os.path.abspath(full)
    STATE['explorer'] = src


def vault_txids():
    """The current vault's funding and spend txids, for the Explorer tab's links: mainnet only, as the index is."""
    out = dict(funding=None, spend=None)
    if STATE['network'] != 'main': return out
    for k in out:
        raw = read_text(k)
        try: out[k] = txm.parse_tx(bytes.fromhex(raw)).txid() if raw else None
        except (ValueError, IndexError): pass
    return out


ROUTES = {'/api/settings': api_settings, '/api/new': api_new, '/api/deposit': api_deposit, '/api/fetch': api_fetch,
          '/api/deposit_paid': api_deposit_paid, '/api/lock_paid': api_lock_paid, '/api/fundtx': api_fundtx,
          '/api/funding': api_funding, '/api/spend': api_spend, '/api/spend_size': api_spend_size,
          '/api/measure': api_measure, '/api/vault': api_vault, '/api/node': api_node, '/api/node/pay': api_node_pay,
          '/api/node/mine': api_node_mine, '/api/explorer': api_explorer, '/api/funding_status': api_funding_status,
          '/api/spend_status': api_spend_status}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):                        # quiet
        pass

    def _host_ok(self):
        port = self.server.server_address[1]
        return self.headers.get('Host') in (f'127.0.0.1:{port}', f'localhost:{port}')

    def _send(self, code, body, kind='application/json', fonts=False):
        data = body if isinstance(body, bytes) else (json.dumps(body) if kind == 'application/json' else body).encode()
        self.send_response(code)
        self.send_header('Content-Type', kind + '; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'"
                         + ("; font-src data:" if fonts else ''))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if not self._host_ok(): return self._send(403, {'error': 'host'})
        if u.path == '/':
            if not secrets.compare_digest(parse_qs(u.query).get('t', [''])[0], TOKEN):
                return self._send(403, 'Open the address that tools/pqsb_app.py printed.', 'text/plain')
            return self._send(200, PAGE.replace('__TOKEN__', TOKEN), 'text/html')
        if u.path == '/explorer':                    # the Explorer tab's page: the token in its address, as the main page's
            if not secrets.compare_digest(parse_qs(u.query).get('t', [''])[0], TOKEN):
                return self._send(403, 'Open the address that tools/pqsb_app.py printed.', 'text/plain')
            return self._send(200, explorer_page(), 'text/html')
        if u.path == '/explainer':                   # the How it works tab: a page in this folder, its fonts written in
            if not secrets.compare_digest(parse_qs(u.query).get('t', [''])[0], TOKEN):
                return self._send(403, 'Open the address that tools/pqsb_app.py printed.', 'text/plain')
            with open(EXPLAINER_PAGE, 'rb') as f: return self._send(200, f.read(), 'text/html', fonts=True)
        if u.path == '/api/state':
            if not secrets.compare_digest(self.headers.get('X-Token', ''), TOKEN): return self._send(403, {'error': 'token'})
            return self._send(200, state())
        self._send(404, {'error': 'not found'})

    def do_POST(self):
        if not self._host_ok() or not secrets.compare_digest(self.headers.get('X-Token', ''), TOKEN):
            return self._send(403, {'error': 'token or host'})
        fn = ROUTES.get(urlparse(self.path).path)
        if not fn: return self._send(404, {'error': 'not found'})
        try:
            n = int(self.headers.get('Content-Length', 0))
            got = fn(json.loads(self.rfile.read(n) or b'{}'))
            if isinstance(got, str): return self._send(409, {'error': got})
            self._send(200, dict(ok=True, **(got or {})))
        except FieldError as e:
            self._send(400, {'error': str(e), 'field': e.field})
        except (ValueError, json.JSONDecodeError) as e:
            self._send(400, {'error': str(e)})
        except RuntimeError as e:                                         # the regtest node refused a call
            self._send(400, {'error': f'the regtest node refused it: {e}'})
        except OSError as e:                                              # the regtest node did not answer
            self._send(400, {'error': f'the regtest node did not answer ({e}): stop it and start it again'})
        except Exception as e:                                            # noqa: BLE001  never leave the page unanswered
            self._send(500, {'error': f'{type(e).__name__}: {e}'})


PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Practical Quantum Safe Bitcoin</title>
<style>
/* Espresso: cream ground, espresso ink, caramel accent. An Operate surface: standard controls, the brand in palette and detail.
   Signature move: the time table is the picker, its row the level and its column the hardware. */
:root { color-scheme: light; --bg: #fff7ef; --surface: #fffaf5; --tint: #fcebde; --ink: #270903; --muted: #6b4a3a;
  --line: #e8cfb8; --line-strong: #d4b28b; --accent: #b67237; --btn: #270903; --btn-ink: #fff7ef; --sel: #f6dcc3;
  --ok: #3e7448; --ok-bg: #e6f0e3; --bad: #a63a24; --bad-bg: #f9e1da; --log-bg: #270903; --log-ink: #fcebde;
  --text: 'PP Neue Montreal', 'Inter', system-ui, -apple-system, 'Segoe UI', sans-serif;
  --mono: 'IBM Plex Mono', ui-monospace, 'SF Mono', Menlo, monospace; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { color-scheme: dark; --bg: #1a0904; --surface: #25110a;
  --tint: #2e170d; --ink: #fff7ef; --muted: #dcc0ab; --line: #40251a; --line-strong: #5a3828; --accent: #de9e67; --btn: #fcebde;
  --btn-ink: #270903; --sel: #4a2615; --ok: #8fc79a; --ok-bg: #1d2d1f; --bad: #ee8a6b; --bad-bg: #3a1a12; --log-bg: #120502; --log-ink: #f3dcc6; } }
:root[data-theme="dark"] { color-scheme: dark; --bg: #1a0904; --surface: #25110a; --tint: #2e170d; --ink: #fff7ef; --muted: #dcc0ab;
  --line: #40251a; --line-strong: #5a3828; --accent: #de9e67; --btn: #fcebde; --btn-ink: #270903; --sel: #4a2615; --ok: #8fc79a;
  --ok-bg: #1d2d1f; --bad: #ee8a6b; --bad-bg: #3a1a12; --log-bg: #120502; --log-ink: #f3dcc6; }
* { box-sizing: border-box; min-width: 0; }
html { accent-color: var(--accent); }
body { margin: 0; background: var(--bg); color: var(--ink); font: 15px/1.5 var(--text); -webkit-font-smoothing: antialiased; }
::selection { background: var(--sel); color: var(--ink); }
main { max-width: 1180px; margin: 0 auto; padding: 32px 16px 72px; display: grid; gap: 16px; }
h1 { font-size: 28px; line-height: 1.1; letter-spacing: -0.02em; font-weight: 500; margin: 0; }
h2 { font-size: 18px; line-height: 1.25; font-weight: 500; margin: 0; }
h3 { font-size: 15px; font-weight: 500; margin: 16px 0 6px; }
p { margin: 0; }
a { color: var(--ink); text-decoration-color: var(--accent); text-underline-offset: 3px; text-decoration-thickness: 1.5px; }
.top { display: flex; justify-content: space-between; align-items: end; gap: 8px 24px; flex-wrap: wrap; padding-bottom: 4px; }
.top p { color: var(--muted); margin-top: 6px; max-width: 60ch; }
h1 { display: flex; align-items: center; gap: 10px; }
.logo { width: 30px; height: 30px; flex: none; }
.top p.caution { color: var(--ink); font-size: 14px; padding: 6px 10px; border: 1px solid var(--line-strong); border-radius: 8px; background: var(--tint); display: inline-block; max-width: none; }
.status { font: 13px/1.4 var(--mono); color: var(--muted); text-align: right; }
.card { background: var(--surface); border: 1px solid var(--line); border-radius: 12px; padding: 20px; }
.card > h2 + * { margin-top: 12px; }
.mute { color: var(--muted); } .ok { color: var(--ok); } .warn { color: var(--bad); }
.hidden { display: none !important; }
.modes { border: 0; padding: 0; margin: 14px 0 0; display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 10px; }
.modes legend { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
.mode { position: relative; display: grid; gap: 2px; padding: 14px 16px 14px 44px; border: 1px solid var(--line-strong); border-radius: 10px;
  background: var(--bg); cursor: pointer; transition: border-color .15s, background .15s; }
.mode:hover { border-color: var(--accent); }
.mode input { position: absolute; left: 16px; top: 17px; width: 16px; height: 16px; margin: 0; }
.mode b { font-weight: 500; font-size: 16px; }
.mode span { color: var(--muted); font-size: 13px; }
.mode:has(input:checked) { border-color: var(--ink); background: var(--tint); box-shadow: inset 0 0 0 1px var(--ink); }
.mode:has(input:focus-visible) { outline: 2px solid var(--accent); outline-offset: 2px; }
.net { display: inline-flex; margin-top: 14px; padding: 3px; border: 1px solid var(--line-strong); border-radius: 10px; background: var(--bg); }
.net label { position: relative; display: block; cursor: pointer; }
.net input { position: absolute; opacity: 0; inset: 0; margin: 0; cursor: pointer; }
.net span { display: block; min-width: 108px; padding: 8px 16px; border-radius: 7px; text-align: center; font: 500 15px var(--text); color: var(--muted); transition: background .15s, color .15s; }
.net label:hover span { color: var(--ink); }
.net input:checked + span { background: var(--btn); color: var(--btn-ink); }
.net input:focus-visible + span { outline: 2px solid var(--accent); outline-offset: 2px; }
.reg { margin-top: 12px; padding: 14px 16px; border-radius: 10px; background: var(--tint); }
.reg .grid { margin-top: 10px; }
.nodebar { display: flex; justify-content: space-between; align-items: center; gap: 10px 16px; flex-wrap: wrap; margin-top: 12px;
  padding-top: 12px; border-top: 1px solid var(--line-strong); }
.nodebar .row { margin-top: 0; }
.dot { display: inline-block; width: 8px; height: 8px; margin-right: 8px; border-radius: 50%; background: var(--line-strong); vertical-align: 1px; }
.dot.on { background: var(--ok); }
.nodepay { padding: 14px 16px; border-radius: 10px; background: var(--tint); }
.nodepay .row { margin-top: 10px; align-items: end; } .nodepay label { flex: 0 1 200px; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px 14px; margin-top: 14px; }
.wide { grid-column: 1 / -1; }
@media (min-width: 700px) { .picks { grid-template-columns: minmax(0, 1fr) minmax(0, 2fr) minmax(0, 1fr); } }
label { display: block; font-size: 13px; color: var(--muted); }
input:not([type=radio]), select, textarea { display: block; width: 100%; margin-top: 4px; min-height: 40px; padding: 8px 10px;
  border: 1px solid var(--line-strong); border-radius: 8px; background: var(--bg); color: var(--ink); font: 15px var(--text); }
input.code, textarea { font: 14px var(--mono); }
textarea { min-height: 72px; resize: vertical; }
input:focus-visible, select:focus-visible, textarea:focus-visible, button:focus-visible, summary:focus-visible, tr:focus-visible, th:focus-visible {
  outline: 2px solid var(--accent); outline-offset: 2px; }
::placeholder { color: var(--muted); opacity: 1; }
.note { margin-top: 12px; color: var(--muted); font-size: 14px; }
.row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-top: 14px; }
button { min-height: 40px; padding: 8px 16px; border: 1px solid var(--btn); border-radius: 8px; background: var(--btn); color: var(--btn-ink);
  font: 500 15px var(--text); cursor: pointer; transition: opacity .15s, background .15s; }
button:hover:not(:disabled) { opacity: .88; }
button.quiet { background: transparent; color: var(--ink); border-color: var(--line-strong); }
button.quiet:hover:not(:disabled) { background: var(--tint); opacity: 1; }
button:disabled { opacity: .4; cursor: default; }
.est { font-size: 20px; line-height: 1.3; font-weight: 500; letter-spacing: -0.01em; max-width: 46ch; }
.tablewrap { overflow-x: auto; margin: 14px -20px 0; padding: 0 20px; }
table { border-collapse: collapse; width: 100%; font-size: 14px; }
th, td { text-align: right; padding: 8px 10px; border-bottom: 1px solid var(--line); white-space: nowrap; }
th:first-child, td:first-child { text-align: left; padding-left: 8px; }
th { color: var(--muted); font-weight: 500; font-size: 13px; vertical-align: bottom; white-space: normal; line-height: 1.3; }
th.hw { cursor: pointer; border-radius: 8px 8px 0 0; } th.hw:hover { color: var(--ink); }
td { font-variant-numeric: tabular-nums; } td.tries { font-family: var(--mono); font-size: 13px; color: var(--muted); }
tbody tr { cursor: pointer; } tbody tr:hover td { background: var(--tint); }
.pick { background: var(--tint); } th.pick { color: var(--ink); }
tr.on td { background: var(--sel); font-weight: 500; } tr.on td.pick { background: var(--sel); }
.vhead { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.vhead button { margin: 0; }
.vtools { display: flex; justify-content: space-between; align-items: center; gap: 10px 16px; flex-wrap: wrap; margin-top: 14px; }
.fwrap { position: relative; }
.fbtn { display: inline-flex; align-items: center; gap: 8px; min-height: 36px; padding: 6px 12px; }
.fbtn svg { width: 16px; height: 16px; }
.fbtn[aria-expanded="true"], .fbtn.on { background: var(--tint); border-color: var(--ink); }
.fmenu { position: absolute; top: calc(100% + 6px); left: 0; z-index: 10; min-width: 220px; padding: 6px; background: var(--surface);
  border: 1px solid var(--line-strong); border-radius: 10px; box-shadow: 0 10px 28px rgba(39, 9, 3, .16), 0 2px 4px rgba(39, 9, 3, .08); }
.fitem { display: flex; width: 100%; gap: 10px; align-items: center; min-height: 40px; padding: 8px 10px; margin: 0; border: 0;
  border-radius: 7px; background: transparent; color: var(--ink); font: 15px var(--text); text-align: left; }
.fitem:hover, .fitem:focus-visible { background: var(--tint); opacity: 1; outline-offset: -2px; }
.fitem .box { width: 18px; height: 18px; flex: none; display: grid; place-items: center; border: 1px solid var(--line-strong);
  border-radius: 5px; background: var(--bg); color: var(--btn-ink); }
.fitem .box svg { width: 12px; height: 12px; visibility: hidden; }
.fitem[aria-checked="true"] .box { background: var(--btn); border-color: var(--btn); } .fitem[aria-checked="true"] .box svg { visibility: visible; }
.fsep { height: 1px; margin: 6px 4px; background: var(--line); }
.fitem.reset { color: var(--muted); font-size: 14px; }
.vlist { display: grid; gap: 8px; margin-top: 12px; }
.vrow { display: grid; grid-template-columns: minmax(72px, auto) minmax(0, 1fr) auto auto; gap: 4px 16px; align-items: center;
  width: 100%; min-height: 52px; padding: 10px 16px; text-align: left; border: 1px solid var(--line-strong); border-radius: 10px;
  background: var(--bg); color: var(--ink); font: 15px var(--text); transition: border-color .15s, background .15s; }
.vrow:hover { border-color: var(--accent); background: var(--bg); opacity: 1; }
.vrow[aria-current="true"] { border-color: var(--ink); background: var(--tint); box-shadow: inset 0 0 0 1px var(--ink); }
.vrow .vn { font: 500 14px var(--mono); } .vrow .vd { color: var(--muted); font-size: 14px; }
.vrow .vs { font-variant-numeric: tabular-nums; font-size: 14px; text-align: right; color: var(--muted); }
.chip { font-size: 12px; padding: 2px 8px; border-radius: 999px; border: 1px solid var(--line-strong); color: var(--muted); white-space: nowrap; background: var(--bg); }
.chip.funded { border-color: var(--accent); color: var(--ink); } .chip.spent { border-color: var(--ok); color: var(--ok); background: var(--ok-bg); }
.chip.new { border-style: dashed; } .chip.spend { border-color: var(--accent); color: var(--ink); }
.fielderr { display: block; margin-top: 6px; padding: 6px 10px; border-radius: 6px; background: var(--bad-bg); border: 1px solid var(--bad);
  color: var(--ink); font-size: 13px; line-height: 1.4; }
[aria-invalid="true"] { border-color: var(--bad) !important; }
.vmore { margin-top: 14px; } .vmore select { margin-top: 0; }
.vempty { margin-top: 12px; padding: 14px 16px; border: 1px dashed var(--line-strong); border-radius: 10px; color: var(--muted); font-size: 14px; }
@media (max-width: 600px) { .vrow { grid-template-columns: minmax(0, 1fr) auto; } .vrow .vd { grid-column: 1 / -1; grid-row: 2; } .vrow .vs { display: none; } }
.vpath { font: 13px var(--mono); color: var(--muted); overflow-wrap: anywhere; }
.netrow { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; }
.netrow .mute { margin-top: 14px; flex: 1 1 260px; font-size: 14px; }
.modes:disabled .mode { cursor: default; } .modes:disabled .mode:not(:has(input:checked)) { opacity: .5; }
.net:has(input:disabled) { opacity: .7; } .net:has(input:disabled) label { cursor: default; }
.workspace { display: grid; gap: 16px; }
@media (min-width: 1000px) { .workspace { grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr); align-items: start; }
  .out { position: sticky; top: 16px; } .out .log { max-height: calc(100vh - 120px); min-height: 380px; } }
.steptabs { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 4px; padding: 4px; background: var(--bg);
  border: 1px solid var(--line); border-radius: 10px; }
.steptab { display: flex; gap: 10px; align-items: center; text-align: left; min-height: 52px; padding: 8px 10px; border: 0;
  border-radius: 7px; background: transparent; color: var(--ink); }
.steptab:hover:not(:disabled) { background: var(--tint); opacity: 1; }
.steptab[aria-selected="true"] { background: var(--surface); box-shadow: 0 1px 3px rgba(39, 9, 3, .10), 0 0 0 1px var(--line-strong); }
.steptab .tl { display: grid; line-height: 1.25; } .steptab b { font-weight: 500; font-size: 15px; }
.steptab small { font-size: 12px; color: var(--muted); } .steptab.done small { color: var(--ok); }
.mark { width: 28px; height: 28px; flex: none; border-radius: 50%; display: grid; place-items: center; font: 500 13px var(--text);
  border: 1px solid var(--line-strong); color: var(--muted); background: var(--bg); }
.steptab.now .mark { background: var(--btn); color: var(--btn-ink); border-color: var(--btn); }
.steptab.done .mark { background: var(--ok-bg); color: var(--ok); border-color: var(--ok); }
.panel { margin-top: 18px; }
.paneltitle { font-size: 20px; letter-spacing: -0.01em; }
.estline { margin-top: 2px; font-size: 15px; } .estline b { font-weight: 500; }
.running::before { content: ''; display: inline-block; width: 8px; height: 8px; margin-right: 8px; border-radius: 50%; background: var(--accent);
  vertical-align: 1px; animation: pulse 1.2s ease-in-out infinite; }
@keyframes pulse { 50% { opacity: .3; } }
.body > * + * { margin-top: 12px; }
.address { font: 15px/1.45 var(--mono); word-break: break-all; padding: 12px 14px; background: var(--tint); border: 1px solid var(--line); border-radius: 8px; }
.callout { padding: 10px 14px; border-radius: 8px; background: var(--tint); font-size: 14px; overflow-wrap: anywhere; }
.callout .row { margin-top: 10px; }
#luck { margin: 12px 0 16px; max-width: 78ch; }
.callout.ok { background: var(--ok-bg); color: var(--ink); }
pre { background: var(--tint); border-radius: 8px; padding: 10px 12px; overflow: auto; max-height: 120px; font: 12.5px/1.45 var(--mono);
  white-space: pre-wrap; word-break: break-all; margin: 0; }
details > summary { cursor: pointer; color: var(--ink); font-weight: 500; list-style-position: outside; }
details.inner { border-top: 1px solid var(--line); padding-top: 12px; }
details.inner > summary { font-size: 14px; }
details[open] > summary { margin-bottom: 10px; }
.tabs { display: flex; gap: 6px; }
.tabs button[aria-selected="true"] { background: var(--tint); border-color: var(--ink); }
.log { background: var(--log-bg); color: var(--log-ink); max-height: 300px; padding: 12px 14px; font-size: 12.5px; border-radius: 8px; margin-top: 12px; }
.jobline { display: flex; justify-content: space-between; gap: 12px; align-items: baseline; flex-wrap: wrap; }
#err { position: sticky; top: 8px; z-index: 5; padding: 10px 14px; border-radius: 8px; background: var(--bad-bg); color: var(--ink);
  border: 1px solid var(--bad); display: flex; justify-content: space-between; gap: 12px; align-items: center; }
#err button { min-height: 32px; padding: 4px 10px; }
@media (max-width: 600px) { main { padding-top: 20px; } .card { padding: 16px; } .tablewrap { margin: 14px -16px 0; padding: 0 16px; }
  .status { text-align: left; } th, td { padding: 7px 6px; } .steptab { flex-direction: column; align-items: flex-start; gap: 6px; } }
.viewbar { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px 12px; }
body:not(.explore) #ex_reload { display: none; }
.views { display: inline-flex; padding: 3px; border: 1px solid var(--line-strong); border-radius: 10px; background: var(--bg); justify-self: start; }
.views button { min-width: 140px; min-height: 0; padding: 8px 16px; border: 0; border-radius: 7px; background: transparent; color: var(--muted); font: 500 15px var(--text); }
.views button:hover { color: var(--ink); opacity: 1; }
.views button[aria-selected="true"] { background: var(--btn); color: var(--btn-ink); }
body.explore main > :not(header):not(.viewbar):not(#explorer):not(#err) { display: none !important; }
body:not(.explore) #explorer { display: none; }
body.learn main > :not(header):not(.viewbar):not(#learn):not(#err) { display: none !important; }
body:not(.learn) #learn { display: none; }
#explorer .exbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
#explorer .exbar:not(:has(button)) { display: none; }
#explorer .exlinks { display: flex; flex-wrap: wrap; gap: 8px; }
#explorer .exbar button { min-height: 36px; padding: 6px 14px; }
#ex_frame, #lr_frame { display: block; width: 100%; min-height: 640px; margin-top: 16px; border: 0; background: transparent; }
@media (max-width: 600px) { .viewbar .views { flex: 1 1 100%; } .views { display: flex; } .views button { flex: 1; min-width: 0; } }
@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
</style></head><body><main>
<div id="err" class="hidden" role="alert"><span id="err_text"></span><button class="quiet" onclick="hideErr()">Dismiss</button></div>

<header class="top">
  <div><h1><svg class="logo" viewBox="0 0 64 64" aria-hidden="true"><path fill="#f7931a" d="M63.04 39.741c-4.274 17.143-21.638 27.575-38.783 23.301C7.12 58.768-3.313 41.404.962 24.262 5.234 7.117 22.597-3.317 39.737.957c17.144 4.274 27.576 21.64 23.302 38.784z"/><path fill="#fff" d="M46.11 27.441c.636-4.258-2.606-6.547-7.039-8.074l1.438-5.768-3.512-.875-1.4 5.616c-.922-.23-1.87-.447-2.812-.662l1.41-5.653-3.509-.875-1.439 5.766c-.764-.174-1.514-.346-2.242-.527l.004-.018-4.842-1.209-.934 3.75s2.605.597 2.55.634c1.422.355 1.68 1.296 1.636 2.042l-1.638 6.571c.098.025.225.061.365.117l-.37-.092-2.297 9.205c-.174.432-.615 1.08-1.609.834.035.051-2.552-.637-2.552-.637l-1.743 4.019 4.57 1.139c.85.213 1.683.436 2.502.646l-1.453 5.835 3.507.875 1.44-5.772c.957.26 1.887.5 2.797.726L27.504 50.8l3.511.875 1.453-5.823c5.987 1.133 10.49.676 12.384-4.739 1.527-4.36-.076-6.875-3.226-8.515 2.294-.529 4.022-2.038 4.483-5.155zM38.087 38.69c-1.086 4.36-8.426 2.003-10.807 1.412l1.928-7.729c2.38.594 10.011 1.77 8.88 6.317zm1.085-11.312c-.99 3.966-7.1 1.951-9.083 1.457l1.748-7.01c1.983.494 8.367 1.416 7.335 5.553z"/></svg>Practical Quantum Safe Bitcoin</h1>
    <p>Spend Bitcoin from your own hardware, quantum safe!</p>
    <p class="caution">Note: This software is experimental and should not be used for large transfers. Secrets are stored in plaintext in this demo.</p></div>
</header>

<div class="viewbar">
<div class="views" role="tablist" aria-label="View">
  <button role="tab" id="v_build" aria-selected="true" aria-controls="v_build_panel">Send PQSB</button>
  <button role="tab" id="v_explore" aria-selected="false" aria-controls="explorer">Explorer</button>
  <button role="tab" id="v_learn" aria-selected="false" aria-controls="learn">How it works</button>
</div>
  <button class="quiet" id="ex_reload" type="button">Refresh</button>
</div>
<span id="v_build_panel" hidden></span>

<section id="explorer" role="tabpanel" aria-labelledby="v_explore">
  <div class="exbar">
    <div class="exlinks" id="ex_vault"></div></div>
  <iframe id="ex_frame" title="PQSB explorer" allow="clipboard-write"></iframe>
</section>

<section id="learn" role="tabpanel" aria-labelledby="v_learn">
  <iframe id="lr_frame" title="How a PQSB lock works"></iframe>
</section>

<section class="card" aria-labelledby="h_vaults">
  <div class="vhead"><h2 id="h_vaults">Vaults</h2><button onclick="post('/api/vault', {new: true})">New vault</button></div>
  <p class="note">Each payment requires a new set of secrets to maintain maximum security. Generate a new vault for each new transaction.</p>
  <div class="vtools">
    <div class="fwrap">
      <button type="button" class="quiet fbtn" id="fbtn" aria-haspopup="true" aria-expanded="false" aria-controls="fmenu"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 3h11l-4.25 5v4.5l-2.5-1.25V8z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/></svg><span id="flabel">Filter</span></button>
      <div class="fmenu hidden" id="fmenu" role="menu" aria-label="Show vaults that are">
        <button type="button" class="fitem" role="menuitemcheckbox" data-status="secrets set up" aria-checked="true"><span class="box"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></span>Secrets set up</button>
        <button type="button" class="fitem" role="menuitemcheckbox" data-status="funded" aria-checked="true"><span class="box"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></span>Funded</button>
        <button type="button" class="fitem" role="menuitemcheckbox" data-status="spend built" aria-checked="true"><span class="box"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></span>Spend built</button>
        <button type="button" class="fitem" role="menuitemcheckbox" data-status="spent" aria-checked="true"><span class="box"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></span>Spent</button>
        <div class="fsep" role="separator"></div>
        <button type="button" class="fitem reset" role="menuitem" id="fall">Show all</button>
      </div>
    </div>
    <span class="mute" id="vcount"></span>
  </div>
  <div class="vlist" id="vlist"></div>
  <div class="vmore hidden" id="vmore"><label class="vh">More vaults<select id="vsel" onchange="openVault(this.value)"></select></label></div>
  <details class="inner" style="margin-top:12px"><summary>Vaults folder</summary>
    <label>Vaults folder: each vault is a folder inside it<input id="home" class="code" onchange="post('/api/settings', settingsBody({home: v('home')}))" spellcheck="false"></label>
  </details>
</section>

<section class="card" aria-labelledby="h_lock">
  <div class="vhead"><h2 id="h_lock"><span id="vname"></span></h2><span class="vpath" id="vpath"></span></div>
  <fieldset class="modes" id="modeset"><legend>Mode</legend>
    <label class="mode"><input type="radio" name="mode" value="segwit" onchange="modeChanged()">
      <b>SegWit PQSB</b><span>Sent to the mempool. Any wallet pays it and any node relays the spend. 64 to 95 bits.</span></label>
    <label class="mode"><input type="radio" name="mode" value="legacy" onchange="modeChanged()">
      <b>Legacy PQSB</b><span>Sent to a miner. Both transactions are nonstandard. 92 to 140 bits.</span></label>
  </fieldset>
  <div class="netrow">
  <div class="net" role="radiogroup" aria-label="Network">
    <label><input type="radio" name="network" value="main" onchange="netChanged()"><span>Mainnet</span></label>
    <label><input type="radio" name="network" value="regtest" onchange="netChanged()"><span>Regtest</span></label>
  </div>
  <span class="mute hidden" id="fixed"></span>
  </div>
  <div class="reg hidden" id="reg_box">
    <p>Regtest is a private test network with play coins. Start the regtest node below for a wallet that pays and mines
      for you.</p>
    <div class="grid"><label class="wide">Bitcoin Core folder, which holds bitcoind<input id="bitcoin_bin" class="code" placeholder="…/bitcoin-28.1/bin" onchange="save()" spellcheck="false"><span class="mute">Kept for the next run.</span></label></div>
    <div class="nodebar">
      <span><span class="dot" id="node_dot"></span><span id="node_text">Regtest node: not running. Start it for a wallet of play coins that pays and mines for you.</span></span>
      <div class="row"><button id="b_node" onclick="post('/api/node', {start: true})">Start regtest node</button>
        <button class="quiet hidden" id="b_node_stop" onclick="post('/api/node', {stop: true})">Stop node</button></div>
    </div>
  </div>
  <p class="note hidden" id="slip">Legacy transactions skip the mempool: submit them to a miner that takes nonstandard transactions, such as
    <a href="https://slipstream.mara.com/">MARA Slipstream</a>.</p>
  <div class="grid picks">
    <label>Security level<select id="level" onchange="save()"></select></label>
    <label>Hardware, for the time to sign<select id="hardware" onchange="save()"></select></label>
    <p class="estline wide" id="est_short" aria-live="polite"></p>
    <p class="note wide hidden" id="lowlvl">Levels under 80 bits suit a first try. For real value, choose 80 bits or more.</p>
  </div>
</section>

<div class="workspace">
<section class="card work" aria-label="Steps">
  <div class="steptabs" role="tablist" aria-label="Steps">
    <button role="tab" class="steptab" id="tb1" aria-controls="st1" onclick="showStep(1)"><span class="mark" id="m1">1</span><span class="tl"><b>Setup secrets</b><small id="t1"></small></span></button>
    <button role="tab" class="steptab" id="tb2" aria-controls="st2" onclick="showStep(2)"><span class="mark" id="m2">2</span><span class="tl"><b>Fund PQSB vault</b><small id="t2"></small></span></button>
    <button role="tab" class="steptab" id="tb3" aria-controls="st3" onclick="showStep(3)"><span class="mark" id="m3">3</span><span class="tl"><b>Spend PQSB</b><small id="t3"></small></span></button>
  </div>
<section class="panel" id="st1" role="tabpanel" aria-labelledby="tb1">
  <div class="body">
    <h2 class="paneltitle">Setup secrets</h2>
    <p class="mute">LOCK.json holds the secrets. Back up the folder before you fund the vault: without it the coins cannot be
      spent. Never share it; this page never reads it.</p>
    <div class="row"><button id="b_new" onclick="post('/api/new')">Set up secrets</button><span id="s_new" class="mute"></span></div>
  </div>
</section>

<section class="panel" id="st2" role="tabpanel" aria-labelledby="tb2">
  <div class="body">
    <h2 class="paneltitle">Fund PQSB vault</h2>
    <div class="nodepay hidden" id="nodepay">
      <p>Fund it from the regtest node's wallet: one click pays the vault, mines the payment and records it as the vault's
        funding.</p>
      <div class="row"><label>Amount, sats<input id="node_sats" inputmode="numeric" value="100000"></label>
        <button onclick="post('/api/node/pay', {sats: v('node_sats'), fee_rate: v('fund_rate') || 2}, {sats: 'node_sats'})">Pay from the regtest wallet</button></div>
    </div>
    <p class="callout hidden" id="reg_hint"></p>
    <div id="fund_segwit">
      <p class="mute" id="sw_first">Set up the vault's secrets in step 1 first: its address then shows here.</p>
      <div id="addr_box" class="hidden">
       <div id="sw_manual">
        <p class="mute">This is the address of your PQSB vault, fund it to make your bitcoin quantum safe.</p>
        <div class="address" id="address"></div>
        <div class="row"><button class="quiet" onclick="copy('address')">Copy address</button></div>
       <div class="mainonly">
        <p class="mute" id="sw_amount" style="margin-top: 10px"></p>
        <h3>Once you've paid it, enter your payment's txid</h3>
        <label>Your payment's txid, from your wallet<input id="sw_txid" class="code" spellcheck="false"></label>
        <div class="row"><button onclick="pay('sw', true)">Find my payment</button>
          <span class="mute">Asks mempool.space for the payment, which sends it the txid.</span></div>
        <details class="inner" id="sw_paste"><summary>Or paste the payment's raw transaction yourself</summary>
          <label>Your payment's raw transaction, hex, from your wallet or an explorer<textarea id="sw_hex" spellcheck="false"></textarea></label>
          <div class="row"><button class="quiet" onclick="pay('sw', false)">Use this transaction</button>
            <span class="mute">Nothing is sent to mempool.space.</span></div>
        </details>
       </div>
       </div>
        <p class="callout ok hidden" id="outpoint"></p>
        <div class="row hidden" id="sw_next"><button onclick="goSpend()">Go on to the spend</button></div>
      </div>
    </div>
    <div id="fund_legacy">
     <div id="lg_manual">
      <p class="mute">A wallet cannot pay the vault's 10 kB script, so pay this vault's deposit address instead. The page then
        moves that coin into the vault.</p>
      <p class="mute" id="lg_two" style="margin-top: 8px"></p>
      <div class="row"><button id="b_dep" onclick="post('/api/deposit')">Show my deposit address</button></div>
      <div id="dep_box" class="hidden">
        <div class="address" id="deposit"></div>
        <div class="row"><button class="quiet" onclick="copy('deposit')">Copy address</button>
          <span class="mute">One payment, for this vault only. Back up DEPOSIT.key.json with the folder.</span></div>
        <h3>Once you've paid it, enter your payment's txid</h3>
        <div class="grid"><label>Your payment's txid, from your wallet<input id="paid_txid" class="code" spellcheck="false"></label>
          <label>Fee for the funding, sat/vB<input id="fund_rate" inputmode="decimal" value="2" oninput="fees()"></label></div>
        <p class="mute" id="fund_fee"></p>
        <div class="row"><button onclick="pay('lg', true)">Find my payment and build the funding transaction</button>
          <span class="mute">Asks mempool.space for the payment, which sends it the txid.</span></div>
        <details class="inner" id="lg_paste"><summary>Or paste the payment's raw transaction yourself</summary>
          <label>Your payment's raw transaction, hex, from your wallet or an explorer<textarea id="paid_hex" spellcheck="false"></textarea></label>
          <div class="row"><button class="quiet" onclick="pay('lg', false)">Build the funding transaction</button>
            <span class="mute">Nothing is sent to mempool.space.</span></div>
        </details>
      </div>
      <details class="inner"><summary>Advanced: fund from a coin of yours directly</summary>
        <div class="grid">
          <label>Coin that pays, TXID:OUTPUT<input id="coin" class="code" spellcheck="false"></label>
          <label>That coin's amount, sats<input id="coin_sats" inputmode="numeric"></label>
          <label>Amount for the vault, sats<input id="value" inputmode="numeric"></label>
          <label>Fee, sats<input id="fund_fee_sats" inputmode="numeric"></label>
          <label class="wide">Change address<input id="change" class="code" spellcheck="false"></label>
        </div>
        <div class="row tabs" role="tablist"><button class="quiet" role="tab" id="tw" aria-selected="true" onclick="tab('w')">Sign with my wallet</button>
          <button class="quiet" role="tab" id="tk" aria-selected="false" onclick="tab('k')">Sign with a key file</button></div>
        <div id="tab_w" class="body"><p class="mute">Makes an unsigned transaction. Sign it in your wallet, then paste the signed hex.</p>
          <button onclick="fundtx(false)">Make the unsigned transaction</button>
          <div id="unsigned_box" class="hidden"><pre id="unsigned"></pre><div class="row"><button class="quiet" onclick="copy('unsigned')">Copy</button></div></div>
          <label>Signed funding transaction, hex<textarea id="signed" spellcheck="false"></textarea></label>
          <button onclick="post('/api/funding', {hex: v('signed')}, {hex: 'signed'})">Use this signed transaction</button></div>
        <div id="tab_k" class="body hidden"><label>Key file, path<input id="key_path" class="code" spellcheck="false"></label>
          <label>The transaction that paid the coin, hex<textarea id="prev_hex" spellcheck="false"></textarea></label>
          <button onclick="fundtx(true)">Make and sign the funding transaction</button></div>
      </details>
     </div>
      <div id="funding_box" class="hidden"><p class="callout ok" id="funding_done"></p>
        <pre id="funding"></pre><div class="row"><button class="quiet" onclick="copy('funding')">Copy hex</button>
          <button onclick="goSpend()">Go on to the spend</button></div></div>
    </div>
    <div class="callout hidden" id="fund_wait"><span id="fund_wait_text"></span>
      <div class="row"><button class="quiet" id="b_recheck" onclick="goSpend()">Check again</button>
        <button class="quiet" onclick="showStep(3)">Go on anyway</button></div></div>
    <p class="mute hidden" id="fund_check_note">Go on to the spend first asks mempool.space whether the funding is mined, which
      sends it the funding's txid.</p>
  </div>
</section>

<section class="panel" id="st3" role="tabpanel" aria-labelledby="tb3">
  <div class="body">
    <h2 class="paneltitle">Spend PQSB</h2>
    <p class="mute" id="spend_note"></p>
    <p class="callout hidden" id="fund_first"></p>
    <div class="grid"><label>Pay to, an address of yours<input id="to" class="code" spellcheck="false" oninput="sized(); toNote()"><span class="mute hidden" id="to_note">An address of the regtest wallet, filled in for you. Change it to pay elsewhere.</span></label>
      <label>Fee, sat/vB<input id="spend_rate" inputmode="decimal" value="2" oninput="fees()"></label></div>
    <p class="mute" id="spend_fee"></p>
    <div class="row"><button id="b_spend" onclick="post('/api/spend', {to: v('to'), fee_rate: v('spend_rate')}, {to: 'to', fee_rate: 'spend_rate'})">Search and build the spend</button></div>
    <div id="spend_box" class="hidden"><p class="callout ok" id="spend_done"></p>
      <pre id="spend"></pre><div class="row"><button class="quiet" onclick="copy('spend')">Copy hex</button>
        <button class="hidden" id="b_mine_spend" onclick="post('/api/node/mine', {what: 'spend'})">Send it to the regtest node and mine it</button>
        <button class="hidden" id="b_spend_check" onclick="spendCheck()">Check that it is mined</button>
        <button class="quiet" id="b_next" onclick="post('/api/vault', {new: true})">Start the next vault</button></div>
      <p class="callout hidden" id="spend_wait" aria-live="polite"></p>
      <p class="mute hidden" id="spend_check_note">The check asks mempool.space, which sends it the spend's txid.</p></div>
  </div>
</section>
</section>

<section class="card out" id="outcard" aria-labelledby="h_out">
  <div class="jobline"><h2 id="h_out">Output</h2><span id="job" class="mute">Nothing running.</span></div>
  <pre class="log" id="log">The commands this page runs, and what they print, show here.</pre>
</section>
</div>

<section class="card" id="timecard" aria-labelledby="h_time">
  <h2 id="h_time">Time to sign</h2>
  <p class="callout" id="luck">These times are averages, not guarantees. The search is a matter of luck: a single spend can
    finish much sooner or take much longer than the time shown. About half finish within 70% of it, and about one in
    twenty take three times as long or more.</p>
  <div class="tablewrap"><table id="table"></table></div>
  <p class="note">Pick a row for the level and a column for the hardware. <span id="machine"></span></p>
  <div class="row"><button class="quiet" onclick="post('/api/measure')">Measure this machine</button>
    <span class="mute">Runs the search the spend will use for about 10 seconds, then gives this machine's times from the rate it measured.</span></div>
</section>


</main>
<script>
const T = '__TOKEN__';
const v = id => document.getElementById(id).value.trim();
const el = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const CHECK = '<svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
let S = null;
function showErr(m) { el('err_text').textContent = m; el('err').classList.remove('hidden'); }
function hideErr() { el('err').classList.add('hidden'); }
function clearFieldErrs() {
  document.querySelectorAll('.fielderr').forEach(x => x.remove());
  document.querySelectorAll('[aria-invalid]').forEach(x => x.removeAttribute('aria-invalid'));
}
function fieldErr(id, m) {             // what to fix, under the field it is about, with the field in view
  clearFieldErrs(); hideErr();
  const box = el(id), d = box.closest('details'); if (d) d.open = true;
  const note = document.createElement('span'); note.className = 'fielderr'; note.setAttribute('role', 'alert'); note.textContent = m;
  (box.closest('label') || box.parentElement).appendChild(note); box.setAttribute('aria-invalid', 'true');
  box.addEventListener('input', clearFieldErrs, {once: true});
  box.focus({preventScroll: true});
  box.scrollIntoView({block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'});
}
async function call(url, body) {
  const r = await fetch(url, {method: body === undefined ? 'GET' : 'POST', headers: {'X-Token': T, 'Content-Type': 'application/json'},
                              body: body === undefined ? undefined : JSON.stringify(body)});
  const j = await r.json(); if (!r.ok) { const e = new Error(j.error || r.status); e.field = j.field; throw e; } return j;
}
// fields: which box of the page each of the call's fields is, so that what to fix shows at that box
async function post(url, body, fields) {
  try { const j = await call(url, body || {}); hideErr(); clearFieldErrs(); refresh(); if (JOBS.includes(url)) toOutput(); return j; }
  catch (e) { const id = fields && fields[e.field]; if (id) fieldErr(id, e.message); else showErr(e.message); refresh(true); }
}
const mode = () => (document.querySelector('input[name=mode]:checked') || {}).value || 'segwit';
const net = () => (document.querySelector('input[name=network]:checked') || {}).value || 'main';
function levelOptions(m, pick) {
  el('level').innerHTML = S.levels[m].map(b => `<option value="${b}">${b} bits</option>`).join('');
  el('level').value = S.levels[m].includes(pick) ? pick : S.default_level[m];
}
function modeChanged() { levelOptions(mode(), null); save(); }
function netChanged() { el('to').value = ''; toSeen = null; clearFieldErrs(); save(); }   // an address of the other network pays nothing here
function settingsBody(extra) { return Object.assign({network: net(), mode: mode(), level: v('level'), hardware: v('hardware'),
                                                      bitcoin_bin: v('bitcoin_bin')}, extra || {}); }
function save() { post('/api/settings', settingsBody()); }
const MODE_NAME = {segwit: 'SegWit', legacy: 'Legacy'};
const FNAME = {'secrets set up': 'Set up', funded: 'Funded', 'spend built': 'Spend built', spent: 'Spent'};
function shown() { return [...document.querySelectorAll('.fitem[data-status][aria-checked="true"]')].map(x => x.dataset.status); }
function filterLabel() {
  const on = shown(), all = on.length === 4;
  el('flabel').textContent = all ? 'Filter' : on.length ? 'Filter: ' + on.map(x => FNAME[x]).join(', ') : 'Filter: none';
  el('fbtn').classList.toggle('on', !all);
}
function filterSaved() { try { localStorage.setItem('pqsb-vault-filter-2', JSON.stringify(shown())); } catch (e) {} filterLabel(); drawn.vk = null; refresh(); }
try { const f = JSON.parse(localStorage.getItem('pqsb-vault-filter-2') || 'null');
  if (Array.isArray(f)) document.querySelectorAll('.fitem[data-status]').forEach(x => x.setAttribute('aria-checked', f.includes(x.dataset.status))); } catch (e) {}
filterLabel();
function menu(open) {
  el('fmenu').classList.toggle('hidden', !open); el('fbtn').setAttribute('aria-expanded', open);
  if (open) el('fmenu').querySelector('.fitem').focus();
}
el('fbtn').addEventListener('click', () => menu(el('fmenu').classList.contains('hidden')));
el('fmenu').addEventListener('click', e => {
  const b = e.target.closest('.fitem'); if (!b) return;
  if (b.id === 'fall') document.querySelectorAll('.fitem[data-status]').forEach(x => x.setAttribute('aria-checked', 'true'));
  else b.setAttribute('aria-checked', b.getAttribute('aria-checked') !== 'true');
  filterSaved();
});
el('fmenu').addEventListener('keydown', e => {
  const items = [...el('fmenu').querySelectorAll('.fitem')], i = items.indexOf(document.activeElement);
  if (e.key === 'Escape') { menu(false); el('fbtn').focus(); }
  else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length].focus(); }
});
document.addEventListener('click', e => { if (!e.target.closest('.fwrap')) menu(false); });
function openVault(name) { if (S && name && name !== S.vault) post('/api/vault', {name}); }
const vname = x => x.name === '.' ? '(vaults folder)' : x.name;
const vdesc = x => x.fresh ? 'New: choose its settings below, then set up its secrets' :
  `${MODE_NAME[x.mode]} PQSB · ${x.level} bits · ${x.network === 'main' ? 'mainnet' : 'regtest'}`;
function vaultList(s) {
  const keep = shown(), cur = s.vault, all = s.vaults;
  const vis = all.filter(x => x.name === cur || keep.includes(x.status)).sort((a, b) => (b.mtime || 0) - (a.mtime || 0));
  if (!all.some(x => x.name === cur)) vis.unshift({name: cur, fresh: true});
  const mine = vis.find(x => x.name === cur);
  const top = [mine, ...vis.filter(x => x !== mine)].slice(0, 3), rest = vis.filter(x => !top.includes(x));
  el('vlist').innerHTML = top.map(x => `<button type="button" class="vrow" data-vault="${esc(x.name)}" aria-current="${x.name === cur}">
    <span class="vn">${esc(vname(x))}</span><span class="vd">${esc(vdesc(x))}</span>
    <span class="vs">${x.sats != null ? esc(Number(x.sats).toLocaleString()) + ' sats' : ''}</span>
    <span class="chip ${x.fresh ? 'new' : esc(x.status.split(' ')[0])}">${x.fresh ? 'new' : esc(x.status)}</span></button>`).join('');
  el('vmore').classList.toggle('hidden', !rest.length);
  el('vsel').innerHTML = `<option value="">${rest.length} more vault${rest.length === 1 ? '' : 's'}: choose one to open it</option>` +
    rest.map(x => `<option value="${esc(x.name)}">${esc(vname(x) + ' · ' + vdesc(x) + (x.sats != null ? ' · ' + Number(x.sats).toLocaleString() + ' sats' : '') + ' · ' + x.status)}</option>`).join('');
  el('vsel').value = '';
  const hidden = all.filter(x => x.name !== cur && !keep.includes(x.status)).length;
  const total = all.length + (all.some(x => x.name === cur) ? 0 : 1);          // with the new vault, not yet in the folder
  el('vcount').textContent = !all.length ? 'No vaults yet: this is your first.' :
    hidden ? `Showing ${total - hidden} of ${total} vaults` : `${total} vault${total === 1 ? '' : 's'}`;
}
el('vlist').addEventListener('click', e => { const b = e.target.closest('[data-vault]'); if (b && b.getAttribute('aria-current') !== 'true') openVault(b.dataset.vault); });
function pickLevel(b) { el('level').value = b; save(); }
function pickHardware(k) { el('hardware').value = k; save(); }
// The payment that funds the vault, by its txid: found at mempool.space, or its raw transaction pasted.
const PAY = {sw: {txid: 'sw_txid', hex: 'sw_hex', url: '/api/lock_paid', more: () => ({})},
             lg: {txid: 'paid_txid', hex: 'paid_hex', url: '/api/deposit_paid', more: () => ({fee_rate: v('fund_rate')})}};
async function pay(k, find) {
  const p = PAY[k], at = {txid: p.txid, hex: find ? p.txid : p.hex, fee_rate: 'fund_rate'};
  let hex = v(p.hex);
  if (find) { const j = await post('/api/fetch', {txid: v(p.txid)}, at); if (!j || !j.hex) return; hex = j.hex; el(p.hex).value = hex; }
  post(p.url, Object.assign({txid: v(p.txid), hex}, p.more()), at);
}
function fundtx(withKey) {
  const b = {coin: v('coin'), coin_sats: v('coin_sats'), value: v('value'), fee: v('fund_fee_sats'), change: v('change')};
  if (withKey) { b.key_path = v('key_path'); b.prev_hex = v('prev_hex'); }
  post('/api/fundtx', b, {coin: 'coin', coin_sats: 'coin_sats', value: 'value', fee: 'fund_fee_sats', change: 'change', key_path: 'key_path', prev_hex: 'prev_hex'});
}
function fees() {
  if (!S) return;
  const f = parseFloat(v('fund_rate')), s = parseFloat(v('spend_rate'));
  el('fund_fee').textContent = f > 0 && S.vbytes.funding ? `About ${S.vbytes.funding.toLocaleString()} vB: a fee of ${Math.ceil(f * S.vbytes.funding).toLocaleString()} sats, taken from your payment.` : '';
  const vb = SIZE.vb || S.vbytes.spend;                     // for the address entered, once the tool has sized it
  el('spend_fee').textContent = SIZE.err ? SIZE.err : s > 0 ? `About ${vb.toLocaleString()} vB: a fee of ${Math.ceil(s * vb).toLocaleString()} sats, taken from the vault.` : '';
}
// The spend's size depends on the address it pays (a P2WSH or Taproot address takes 12 vB more than P2WPKH): asked of
// the tool for the address entered, and again when the vault or its level changes.
let SIZE = {key: null, vb: null, err: null}, sizeTimer = null;
function sized() { clearTimeout(sizeTimer); sizeTimer = setTimeout(sizeNow, 250); }
async function sizeNow() {
  if (!S) return;
  const to = v('to'), key = JSON.stringify([to, S.vault, S.settings.mode, S.settings.level, S.settings.network]);
  if (key === SIZE.key) return;
  const next = {key, vb: null, err: null};
  if (to) { try { next.vb = (await call('/api/spend_size', {to})).vbytes; } catch (e) { next.err = e.message; } }
  if (v('to') !== to) return;                                // typed on meanwhile: the later answer wins
  SIZE = next; fees();
}
function tab(t) {
  el('tab_w').classList.toggle('hidden', t !== 'w'); el('tab_k').classList.toggle('hidden', t !== 'k');
  el('tw').setAttribute('aria-selected', t === 'w'); el('tk').setAttribute('aria-selected', t === 'k');
}
async function copy(id) { try { await navigator.clipboard.writeText(el(id).textContent); } catch (e) { showErr('Copy did not work here: select the text instead.'); } }
function table(t, s) {
  const head = '<thead><tr><th scope="col">Level</th><th scope="col">Expected tries</th>' + t.columns.map(c =>
    `<th scope="col" class="hw ${c.key === s.hardware ? 'pick' : ''}" tabindex="0" data-hw="${esc(c.key)}">${esc(c.label)}</th>`).join('') + '</tr></thead>';
  const rows = t.rows.map(r => `<tr tabindex="0" data-level="${esc(r.level)}" class="${r.level === s.level ? 'on' : ''}"><td>${esc(r.level)} bits</td><td class="tries">2^${r.log2_tries.toFixed(2)}</td>` +
    t.columns.map(c => `<td class="${c.key === s.hardware ? 'pick' : ''}">${esc(r.when[c.key] || '–')}</td>`).join('') + '</tr>').join('');
  el('table').innerHTML = head + '<tbody>' + rows + '</tbody>';
}
el('table').addEventListener('click', e => { const h = e.target.closest('th[data-hw]'); if (h) return pickHardware(h.dataset.hw);
  const r = e.target.closest('tr[data-level]'); if (r) pickLevel(r.dataset.level); });
el('table').addEventListener('keydown', e => { if (e.key !== 'Enter' && e.key !== ' ') return; e.preventDefault();
  const t = e.target; if (t.dataset.hw) pickHardware(t.dataset.hw); else if (t.dataset.level) pickLevel(t.dataset.level); });
function step(n, done, now, text) {
  el('tb' + n).className = 'steptab ' + (done ? 'done' : now ? 'now' : 'later');
  el('m' + n).innerHTML = done ? CHECK : String(n);
  el('t' + n).textContent = text;
}
let active = null, lastNow = null;
function showStep(n) { active = n; renderTabs(); }
let FUNDCHK = {vault: null, state: null};   // mempool.space's last answer on this vault's funding
async function goSpend() {           // Legacy with the regtest node: going on mines the funding, unless it is mined already
  if (S.node && S.settings.network === 'regtest' && S.settings.mode === 'legacy' && S.funding && !S.spend) {
    try { await call('/api/node/mine', {what: 'funding', if_needed: true}); hideErr(); refresh(); } catch (e) { showErr(e.message); return; }
  } else if (S.settings.network === 'main' && S.funding && !S.spend) {   // mainnet: is the funding mined? Going on anyway is allowed
    const vault = S.vault; FUNDCHK = {vault, state: 'asking'}; fundWait(S);
    let r; try { r = await call('/api/funding_status', {}); } catch (e) { r = {state: 'unknown', why: e.message}; }
    if (S.vault !== vault) return;
    FUNDCHK = Object.assign({vault}, r); fundWait(S);
    if (r.state !== 'mined') return;
  }
  showStep(3);
}
function fundWait(s) {
  const c = FUNDCHK, seg = s.settings.mode === 'segwit', what = seg ? 'payment' : 'funding transaction';
  const on = c.vault === s.vault && !!c.state && c.state !== 'mined' && s.settings.network === 'main' && !!s.funding && !s.spend;
  el('fund_wait').classList.toggle('hidden', !on); el('b_recheck').disabled = c.state === 'asking';
  if (!on) return;
  el('fund_wait_text').textContent = c.state === 'asking' ? `Asking mempool.space whether the ${what} is mined…`
    : c.state === 'mempool' ? `Not mined yet: mempool.space has seen the ${what}, and it waits for a block.`
    : c.state === 'unseen' ? (seg ? 'Not mined yet: mempool.space does not know the payment. Check that your wallet sent it.'
                                  : 'Not mined yet: mempool.space does not show the funding transaction. Submit its hex to a miner, then wait for a block.')
    : `The check did not work: ${c.why}. See in a block explorer whether the ${what} is mined.`;
}
let SPENDCHK = {vault: null, state: null};  // mempool.space's last answer on this vault's spend
async function spendCheck() {
  const vault = S.vault; SPENDCHK = {vault, state: 'asking'}; spendWait(S);
  let r; try { r = await call('/api/spend_status', {}); } catch (e) { r = {state: 'unknown', why: e.message}; }
  if (S.vault !== vault) return;
  SPENDCHK = Object.assign({vault}, r); refresh();
}
function spendWait(s) {
  const c = SPENDCHK, seg = s.settings.mode === 'segwit';
  const on = c.vault === s.vault && !!c.state && c.state !== 'mined' && !!s.spend && !s.spend_mined;
  el('spend_wait').classList.toggle('hidden', !on); el('b_spend_check').disabled = c.state === 'asking';
  if (!on) return;
  el('spend_wait').textContent = c.state === 'asking' ? 'Asking mempool.space whether the spend is mined…'
    : c.state === 'mempool' ? 'Not mined yet: mempool.space has seen the spend, and it waits for a block. Check again in a while.'
    : c.state === 'unseen' ? (seg ? 'Not sent yet, as far as mempool.space knows: it has not seen the spend. Broadcast the hex above, then check again.'
                                  : 'Not mined yet: mempool.space does not show the spend. A nonstandard transaction shows there only once it is mined: submit the hex above to a miner, then wait for a block.')
    : `The check did not work: ${c.why}. See in a block explorer whether the spend is mined.`;
}
const OUT = 'target="_blank" rel="noopener"';   // a link away from the page opens beside it
function spendDone(s, up) {          // what is left to do once the spend is built, or that it is done
  const st = s.settings, seg = st.mode === 'segwit', m = s.spend_mined;
  if (m) return `Spent: the spend is mined${m.height ? ' in block ' + Number(m.height).toLocaleString() : ''}. This vault is finished. Start the next vault for another payment.`;
  if (st.network === 'regtest') return up
    ? (seg ? 'Spend built, not sent yet. <b>Send it to the regtest node and mine it</b> finishes this vault.'
           : 'Spend built, not mined yet. <b>Mine it on the regtest node</b> finishes this vault.')
    : (seg ? 'Spend built, not sent yet. Send it to your regtest node (bitcoin-cli -regtest sendrawtransaction), then mine a block.'
           : 'Spend built, not mined yet. Mine it in a block of your regtest node (bitcoin-cli -regtest generateblock), after the funding.');
  const pages = (s.push_pages || []).map(u => `<a href="${esc(u)}" ${OUT}>${esc(u.replace('https://', ''))}</a>`).join(' or ');
  return seg
    ? `Spend built, not sent yet. Copy the hex below and broadcast it: paste it into a broadcast page, such as ${pages}, or run bitcoin-cli sendrawtransaction on a node of yours. Then check that it is mined.`
    : `Spend built, not sent yet. Copy the hex below and submit it to a miner, such as <a href="https://slipstream.mara.com/" ${OUT}>MARA Slipstream</a>, once the funding is mined. Then check that it is mined.`;
}
let toSeen = null;                   // the vault whose pay-to field the regtest wallet's address was offered to
function toNote() { el('to_note').classList.toggle('hidden', !(S && S.node && S.settings.network === 'regtest' && v('to') && v('to') === S.node.address)); }
function renderTabs() {
  for (const n of [1, 2, 3]) { const on = n === active; el('tb' + n).setAttribute('aria-selected', on); el('tb' + n).tabIndex = on ? 0 : -1; el('st' + n).hidden = !on; }
}
document.querySelector('.steptabs').addEventListener('keydown', e => {
  if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
  const n = active || 1; showStep(e.key === 'ArrowRight' ? n % 3 + 1 : (n + 1) % 3 + 1); el('tb' + active).focus();
});
const JOBS = ['/api/node', '/api/node/pay', '/api/node/mine', '/api/new', '/api/deposit_paid', '/api/fundtx', '/api/spend', '/api/measure'];
function toOutput() {
  const o = el('outcard'), r = o.getBoundingClientRect();
  if (r.top < 0 || r.top > innerHeight - 120) o.scrollIntoView({behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start'});
}
let first = true; const drawn = {};
async function refresh(force) {
  let s; try { s = await call('/api/state'); } catch (e) { return; }
  S = s; const st = s.settings, seg = st.mode === 'segwit';
  const vk = JSON.stringify([s.vaults, s.vault]), switched = drawn.vault !== undefined && drawn.vault !== s.vault;
  if (vk !== drawn.vk) { vaultList(s); drawn.vk = vk; }
  drawn.vault = s.vault;
  if (switched) {                         // another vault: what was typed for the last one does not carry over
    for (const k of ['to', 'sw_txid', 'sw_hex', 'paid_txid', 'paid_hex', 'coin', 'coin_sats', 'value', 'fund_fee_sats', 'change', 'signed', 'key_path', 'prev_hex']) el(k).value = '';
    el('spend_rate').value = '2'; el('fund_rate').value = '2'; clearFieldErrs();
    for (const k of ['sw_paste', 'lg_paste']) el(k).open = false;
  }
  if (first || force || switched) {
    for (const k of ['home', 'bitcoin_bin']) el(k).value = st[k];
    document.querySelectorAll('input[name=mode]').forEach(r => r.checked = r.value === st.mode);
    document.querySelectorAll('input[name=network]').forEach(r => r.checked = r.value === st.network);
    levelOptions(st.mode, st.level); first = false;
  }
  const hk = JSON.stringify(s.hardware);
  if (hk !== drawn.hw) { el('hardware').innerHTML = s.hardware.map(h => `<option value="${esc(h.key)}">${esc(h.label)}</option>`).join(''); drawn.hw = hk; }
  if (document.activeElement !== el('hardware')) el('hardware').value = st.hardware;
  el('slip').classList.toggle('hidden', seg);
  el('vname').textContent = s.vault === '.' ? '(vaults folder)' : s.vault; el('vpath').textContent = st.folder;
  const fixed = !!s.folder_kind;
  el('modeset').disabled = fixed; el('level').disabled = fixed;
  document.querySelectorAll('input[name=network]').forEach(r => r.disabled = fixed);
  el('fixed').classList.toggle('hidden', !fixed);
  el('fixed').textContent = fixed ? 'Mode, network and level are fixed for this vault. They can be changed by starting a new vault.' : '';
  const reg = st.network === 'regtest';
  el('reg_box').classList.toggle('hidden', !reg);
  const node = s.node, up = !!node && reg;
  el('node_dot').classList.toggle('on', up);
  el('node_text').textContent = up ? `Regtest node running: block ${node.height ?? '?'}, wallet ${node.balance != null ? Number(node.balance).toLocaleString(undefined, {maximumFractionDigits: 8}) : '?'} BTC of play coins.`
                                   : 'Regtest node: not running. Start it for a wallet of play coins that pays and mines for you.';
  el('b_node').classList.toggle('hidden', up); el('b_node_stop').classList.toggle('hidden', !up);
  el('nodepay').classList.toggle('hidden', !(up && s.files.lock && !s.funding));
  document.querySelectorAll('.nodeonly').forEach(x => x.classList.toggle('hidden', !up));
  if (up && node.address && toSeen !== s.vault) { toSeen = s.vault; if (!v('to') && !s.spend) { el('to').value = node.address; sized(); } }
  toNote();
  el('b_mine_spend').textContent = seg ? 'Send it to the regtest node and mine it' : 'Mine it on the regtest node';
  document.querySelectorAll('.mainonly').forEach(x => x.classList.toggle('hidden', reg));   // regtest funds from its node only
  el('machine').textContent = s.machine ? `This machine: ${s.machine}.` : '';
  el('lowlvl').classList.toggle('hidden', !(st.network === 'main' && st.mode === 'segwit' && Number(st.level) < 80));
  const col = s.table.columns.find(c => c.key === st.hardware), hwn = !col ? 'the chosen hardware' : col.key === 'auto' ? 'this machine' : col.label;
  el('est_short').innerHTML = s.estimate.when
    ? `<b>${s.estimate.seconds < 1 ? 'Under a second' : 'About ' + esc(s.estimate.when)}</b> to sign at ${esc(st.level)} bits on ${esc(hwn)}, on average.`
    : esc(s.estimate.text);
  const tk = JSON.stringify([s.table, st.hardware, st.level]);
  if (tk !== drawn.table) { const f = document.activeElement, fl = f && f.dataset ? (f.dataset.level || f.dataset.hw) : null;
    table(s.table, st); drawn.table = tk;
    if (fl) { const again = el('table').querySelector(`[data-level="${fl}"], [data-hw="${fl}"]`); if (again) again.focus(); } }
  explorerState(s);
  const made = s.files.lock, funded = !!s.funding, spent = !!s.spend, mined = s.spend_mined;   // spent: the spend is built
  step(1, made, !made, made ? `Set up: ${s.folder_kind ? (s.folder_kind[0] === 'segwit' ? 'SegWit' : 'Legacy') + ' PQSB, ' + s.folder_kind[1] + ' bits' : ''}` : 'Next');
  step(2, funded, made && !funded, funded ? 'Funded' : made ? 'Next' : 'After setup');
  step(3, !!mined, funded && !mined, mined ? (mined.height ? `Mined in block ${Number(mined.height).toLocaleString()}` : 'Mined')
    : spent ? 'Built: not mined yet' : funded ? 'Next' : 'After the funding');
  const nowStep = !made ? 1 : !funded ? 2 : 3;
  if (nowStep !== lastNow) {              // a new step opens itself, but the funding's result stays in view: step 2 says what
    if (!(lastNow === 2 && nowStep === 3 && active === 2 && !switched)) active = nowStep;      // happened, and its button goes on
    lastNow = nowStep;
  }
  renderTabs();
  el('b_new').disabled = made;
  el('s_new').textContent = made ? 'LOCK.json is in the folder.' : '';
  el('fund_segwit').classList.toggle('hidden', !seg); el('fund_legacy').classList.toggle('hidden', seg);
  el('address').textContent = s.address; el('addr_box').classList.toggle('hidden', !s.address);
  const op = s.outpoint ? s.outpoint.split(' ') : null;
  el('outpoint').textContent = op ? `Vault funded: ${Number(op[1]).toLocaleString()} sats, in ${op[0]}. ` +
    (up ? 'The payment is mined on the regtest node, so the vault is ready to spend.' : 'Wait for it to be mined before you broadcast the spend.') : '';
  el('outpoint').classList.toggle('hidden', !op);
  el('sw_first').classList.toggle('hidden', !!s.address); el('sw_manual').classList.toggle('hidden', funded); el('sw_next').classList.toggle('hidden', !funded || spent);
  el('lg_manual').classList.toggle('hidden', funded || reg);
  const fv = s.vbytes.funding, sv = s.vbytes.spend, n = x => x.toLocaleString();
  el('lg_two').textContent = !seg && fv ? `After your payment, Legacy PQSB takes two transactions, both sent to a miner: the funding ` +
    `transaction, about ${n(fv)} vB, and the spend, about ${n(sv)} vB. At 2 sat/vB their fees are about ${n(2 * fv)} and ${n(2 * sv)} sats, ` +
    `${n(2 * (fv + sv))} sats in all, taken from the coin you deposit. Deposit at least ${n(2 * fv + 10000)} sats at that rate: ` +
    `the funding's fee and the 10,000 sats the vault must hold.` : '';
  el('sw_amount').textContent = seg ? `Send one payment only: a vault holds one payment and is spent once. Any amount works above the ` +
    `spend's fee, which is taken from it: about ${n(sv)} vB, so ${n(2 * sv)} sats at 2 sat/vB.` : '';
  const hint = !reg || funded ? '' : !made ? (seg ? '' : "Set up the vault's secrets in step 1 first.")
    : up ? '' : 'Start the regtest node, under Regtest at the top of the page: its wallet funds the vault with one click.';
  el('reg_hint').textContent = hint; el('reg_hint').classList.toggle('hidden', !hint);
  el('funding_done').innerHTML = up
    ? (s.funding_mined ? 'Funding transaction mined on the regtest node: the deposit is in the vault, ready to spend.'
                       : 'Funding transaction ready: it moves the deposit into the vault. <b>Go on to the spend</b> mines it on the regtest node.')
    : 'Funding transaction ready. Copy the hex below and submit it to a miner that takes nonstandard transactions: paste it into the form of <a href="https://slipstream.mara.com/" target="_blank" rel="noopener">MARA Slipstream</a>, for example. Go on once it is mined.';
  fundWait(s); el('fund_check_note').classList.toggle('hidden', !(st.network === 'main' && funded && !spent));
  const minedHere = FUNDCHK.vault === s.vault && FUNDCHK.state === 'mined';
  el('deposit').textContent = s.deposit; el('dep_box').classList.toggle('hidden', !s.deposit);
  el('b_dep').classList.toggle('hidden', !!s.deposit); el('b_dep').disabled = !made;
  for (const k of ['unsigned', 'funding', 'spend']) { el(k).textContent = s[k]; el(k + '_box').classList.toggle('hidden', !s[k]); }
  el('b_spend').disabled = !funded || spent;
  el('fund_first').classList.toggle('hidden', seg || !funded || spent || (up && s.funding_mined) || minedHere);
  el('fund_first').textContent = up ? 'Legacy: the funding transaction is not mined yet. Mining the spend on the regtest node mines it too.'
    : reg ? 'Legacy: the funding transaction (step 2) must be mined before the spend: mine it in a block of your regtest node.'
    : 'Legacy: submit the funding transaction (the hex in step 2) to a miner first. The spend is valid only once the funding is mined.';
  el('spend_note').textContent = (s.estimate.when ? `Searches for ${/^under/.test(s.estimate.when) ? '' : 'about '}${s.estimate.when} on average on the chosen hardware, then ` : 'Searches, then ') +
    'checks the spend with the model and the consensus library, and writes it only if both accept. A vault is spent once.';
  const sd = spent ? spendDone(s, up) : '';
  if (sd !== drawn.sd) { el('spend_done').innerHTML = sd; drawn.sd = sd; }
  el('b_mine_spend').classList.toggle('hidden', !(up && spent && !mined));
  el('b_spend_check').classList.toggle('hidden', !(st.network === 'main' && spent && !mined));
  el('spend_check_note').classList.toggle('hidden', !(st.network === 'main' && spent && !mined));
  el('b_next').className = mined ? '' : 'quiet';            // the next vault leads once this one is finished
  spendWait(s);
  const j = s.job;
  el('job').textContent = j.kind ? `${j.kind}: ${j.running ? 'running' : (j.code === 0 ? 'done' : 'stopped with an error')}, ${j.seconds} s` : 'Nothing running.';
  el('job').className = j.running ? 'mute running' : (j.code === 0 ? 'ok' : (j.kind ? 'warn' : 'mute'));
  if (j.log.length) { el('log').textContent = j.log.join('\n'); el('log').scrollTop = el('log').scrollHeight; }
  sizeNow(); fees();
}

// ---- the Explorer tab: the explorer page of explorer/index.html, served by this tool with the index written in
function exSrc(hash) { return '/explorer?t=' + encodeURIComponent(T) + (hash ? '#' + hash : ''); }
const VIEWS = [['build', 'v_build'], ['explore', 'v_explore'], ['learn', 'v_learn']];
function showView(which, hash) {
  const ex = which === 'explore';
  document.body.classList.toggle('explore', ex); document.body.classList.toggle('learn', which === 'learn');
  for (const [v, id] of VIEWS) el(id).setAttribute('aria-selected', String(v === which));
  try { localStorage.setItem('pqsb-view', which); } catch (e) {}
  if (which === 'learn' && !el('lr_frame').getAttribute('src')) el('lr_frame').src = '/explainer?t=' + encodeURIComponent(T);
  if (!ex) return;
  const f = el('ex_frame');
  if (!f.getAttribute('src')) f.src = exSrc(hash);              // downloaded the first time the tab opens, not before
  else if (hash) f.contentWindow.location.hash = hash;
}
el('v_build').onclick = () => showView('build');
el('v_explore').onclick = () => showView('explore');
el('v_learn').onclick = () => showView('learn');
document.querySelector('.views').addEventListener('keydown', ev => {
  if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
  const i = VIEWS.findIndex(([, id]) => id === document.activeElement.id);
  const to = VIEWS[(i + (ev.key === 'ArrowRight' ? 1 : VIEWS.length - 1)) % VIEWS.length][1]; el(to).focus(); el(to).click();
});
el('ex_reload').onclick = () => { const f = el('ex_frame'); f.src = exSrc((f.contentWindow && f.contentWindow.location.hash || '').slice(1)); };
for (const id of ['ex_frame', 'lr_frame']) el(id).addEventListener('load', () => {   // each frame as tall as its page: one scroll, not two
  const f = el(id), d = f.contentDocument;
  if (!d) return;
  if (id === 'lr_frame') d.head.insertAdjacentHTML('beforeend', '<style>body .page { max-width: none; padding: 16px 0 32px; }</style>');   // the builder's edges
  const fit = () => { f.style.height = Math.max(640, d.documentElement.scrollHeight) + 'px'; };
  fit(); new ResizeObserver(fit).observe(d.body);
});
function explorerState(s) {
  const x = s.explorer || {};
  const links = [['funding', 'View this vault\'s funding'], ['spend', 'View this vault\'s spend']].filter(([k]) => x[k]);
  const key = JSON.stringify(links.map(([k]) => x[k]));
  if (key === drawn.ex) return; drawn.ex = key;
  el('ex_vault').innerHTML = links.map(([k, label]) => `<button type="button" class="quiet" data-ex="${esc(x[k])}">${label}</button>`).join('');
}
el('ex_vault').addEventListener('click', ev => { const b = ev.target.closest('[data-ex]'); if (b) showView('explore', b.dataset.ex); });
try { const v = localStorage.getItem('pqsb-view'); if (v === 'explore' || v === 'learn') showView(v); } catch (e) {}
setInterval(refresh, 1000); refresh();
addEventListener('load', () => {     // How it works is a file of this computer: loaded at the start, so its first click does not wait
  if (!el('lr_frame').getAttribute('src')) el('lr_frame').src = '/explainer?t=' + encodeURIComponent(T);
});
</script></body></html>
'''


# ---------------------------------------------------------------- the self-test, on regtest
def self_test(legacy_level='124', segwit_level='64'):
    """Both modes through the page's own calls, on a throwaway regtest node: SegWit PQSB funded from the lock's address,
    Legacy PQSB from the deposit address; each spend found, checked and mined, and a second spend refused; then this
    machine's rates measured for each mode."""
    import urllib.error
    global SETTINGS
    if not os.environ.get('BITCOIN_BIN'): sys.exit('--self-test needs BITCOIN_BIN')
    SETTINGS = None                              # the test keeps nothing for the next run
    srv = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{srv.server_address[1]}'
    failed = []

    def req(url, body=None, token=TOKEN):
        r = urllib.request.Request(base + url, data=None if body is None else json.dumps(body).encode(),
                                   headers={'X-Token': token, 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(r) as f: return f.status, json.loads(f.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b'{}')

    def wait():
        while True:
            _, s = req('/api/state')
            if not s['job']['running']: return s
            time.sleep(1)

    def check_(name, good, detail=''):
        print(f"  {'ok  ' if good else 'FAIL'} {name}" + (f'   [{detail}]' if detail else ''), flush=True)
        if not good: failed.append(name)

    def settings(folder, mode, level, hw='auto'):
        return req('/api/settings', dict(home=vroot, folder=folder, network='regtest', mode=mode, level=level, hardware=hw,
                                         bitcoin_bin=os.environ['BITCOIN_BIN']))
    vroot = tempfile.mkdtemp(prefix='pqsb-app-vaults-')

    check_('a request without the token is refused', req('/api/state', token='wrong')[0] == 403)
    page = urllib.request.Request(base + '/?t=' + TOKEN, headers={'Host': 'evil.example:80'})
    try: urllib.request.urlopen(page); host_refused = False
    except urllib.error.HTTPError as e: host_refused = e.code == 403
    check_('a request for another host name is refused', host_refused)

    folder = tempfile.mkdtemp(prefix='pqsb-app-', dir=vroot)
    settings(folder, 'segwit', '80', 'm3-gpu')
    _, s = req('/api/state')
    check_('the estimate: SegWit level 80 on the M3 GPU, from the measured rate', '80' in s['estimate']['text']
           and abs(s['estimate']['seconds'] - lock_of('segwit', '80').owner_tries() / estimates.P2WSH_M3) < 1, s['estimate']['text'])
    check_('the table: every SegWit level and every machine', len(s['table']['rows']) == len(LEVELS['segwit'])
           and len(s['table']['columns']) == 1 + len(estimates.HARDWARE))
    check_('a level of the other mode is refused', settings(folder, 'segwit', '124')[0] == 400)

    node = check.Node()
    try:
        for mode, level in (('segwit', segwit_level), ('legacy', legacy_level)):
            folder = tempfile.mkdtemp(prefix=f'pqsb-app-{mode}-', dir=vroot)
            print(f'{mode} PQSB at level {level}, in {folder}', flush=True)
            settings(folder, mode, level)
            req('/api/new', {}); s = wait()
            check_(f'{mode} new: LOCK.json written, mode 600', s['job']['code'] == 0 and s['files']['lock']
                   and oct(os.stat(os.path.join(folder, 'LOCK.json')).st_mode & 0o777) == '0o600',
                   f"code {s['job']['code']}, {s['job']['kind']}, lock {s['files']['lock']}")
            check_('the folder\'s lock keeps its mode and level', settings(folder, 'legacy' if mode == 'segwit' else 'segwit',
                   LEVELS['legacy' if mode == 'segwit' else 'segwit'][0])[0] == 400)
            if mode == 'segwit':
                addr = s['address']
                check_('the lock\'s own address: a regtest P2WSH address', addr.startswith('bcrt1q') and len(addr) == 64, addr)
                check_('no deposit address for SegWit PQSB', req('/api/deposit', {})[0] == 400)
                pid = node.call('sendtoaddress', addr, 0.001); node.call('generatetoaddress', 1, node.addr)
                code, d = req('/api/lock_paid', dict(txid=pid, hex=node.call('gettransaction', pid)['hex']))
                check_('the payment to the lock is the funding', code == 200 and d.get('sats') == 100_000, d.get('outpoint', d))
            else:
                code, d = req('/api/deposit', {})
                addr = d.get('address', '')
                check_('the deposit address: a regtest P2WPKH address, its key file mode 600', code == 200 and addr.startswith('bcrt1q')
                       and oct(os.stat(os.path.join(folder, 'DEPOSIT.key.json')).st_mode & 0o777) == '0o600', addr)
                pid = node.call('sendtoaddress', addr, 0.003); node.call('generatetoaddress', 1, node.addr)
                req('/api/deposit_paid', dict(txid=pid, hex=node.call('gettransaction', pid)['hex'], fee_rate=2)); s = wait()
                check_('the funding from the deposit: signed and accepted by the consensus library', s['job']['code'] == 0
                       and bool(s['funding']) and any('consensus library: accepted' in l for l in s['job']['log']))
                node.call('generateblock', node.addr, [s['funding']])
            t0 = time.time()
            req('/api/spend', dict(to=node.call('getnewaddress'), fee_rate=2)); s = wait()
            check_(f'{mode} spend: written, accepted by the model and the consensus library',
                   s['job']['code'] == 0 and bool(s['spend']) and any('model: accepted' in l and 'consensus library: accepted' in l for l in s['job']['log']),
                   f'{time.time() - t0:.0f} s; ' + next((l.strip() for l in s['job']['log'] if 'found by' in l or 'found in' in l),
                                                         ' | '.join(s['job']['log'][-3:])))
            raw = s['spend']
            if not raw: break
            if mode == 'segwit':
                check_('the SegWit spend passes the mempool under the default relay rules',
                       node.call('testmempoolaccept', [raw])[0]['allowed'])
                node.call('sendrawtransaction', raw); blk = node.call('generatetoaddress', 1, node.addr)[0]
            else:
                blk = node.call('generateblock', node.addr, [raw])['hash']
            txid = txm.parse_tx(bytes.fromhex(raw)).txid()
            check_('the spend is mined', node.call('getrawtransaction', txid, True, blk)['confirmations'] == 1, txid)
            req('/api/spend', dict(to=node.call('getnewaddress'), fee_rate=2)); s = wait()
            check_('a second spend of the lock is refused', s['job']['code'] != 0 and any('already has a spend' in l for l in s['job']['log']))
            settings(folder, mode, level, 'auto')
            req('/api/measure', {}); s = wait()
            check_(f'this machine measured for {mode} PQSB, and the estimate uses it', s['job']['code'] == 0 and mode in MEASURED
                   and 'measured here' in s['estimate']['text'], s['estimate']['text'])
            v = next((x for x in s['vaults'] if x['path'] == folder), None)
            check_(f'{mode}: the vault in the list, its spend built, on regtest', bool(v) and v['status'] == 'spend built' and v['network'] == 'regtest'
                   and v['mode'] == mode and v['level'] == level and v['sats'], v and f"{v['name']}, {v['sats']:,} sats")
            code, _ = req('/api/vault', {'new': True}); _, s2 = req('/api/state')
            check_('a new vault: the next folder, nothing in it yet, its settings free', code == 200 and s2['vault'].startswith('vault-')
                   and not s2['files']['lock'] and s2['folder_kind'] is None, s2['vault'])
            code, _ = req('/api/vault', {'name': os.path.basename(folder)}); _, s3 = req('/api/state')
            check_('the spent vault opens again, with its own mode and level', code == 200 and s3['settings']['folder'] == folder
                   and s3['settings']['mode'] == mode and s3['settings']['level'] == level and bool(s3['spend']))

        # the page's own regtest node: a wallet of play coins that pays the vault and mines its transactions
        print('the page\'s regtest node', flush=True)
        code, _ = req('/api/node', {'start': True}); _, s = req('/api/state')
        check_('the regtest node starts, with a funded wallet', code == 200 and (s['node'] or {}).get('balance', 0) > 1, s['node'])
        for mode, level in (('segwit', segwit_level), ('legacy', legacy_level)):
            req('/api/vault', {'new': True}); _, s = req('/api/state')
            folder = s['settings']['folder']; settings(folder, mode, level)
            req('/api/new', {}); s = wait()
            code, d = req('/api/node/pay', {'sats': 300_000, 'fee_rate': 2}); s = wait()
            check_(f'{mode}: paid from the node\'s wallet, and the funding taken', code == 200 and bool(s['funding']), d)
            if mode == 'legacy':
                code, _ = req('/api/node/mine', {'what': 'funding'})
                check_('legacy: the funding mined by the node', code == 200)
            req('/api/spend', dict(to=NODE.call('getnewaddress'), fee_rate=2)); s = wait()
            code, d = req('/api/node/mine', {'what': 'spend'})
            conf = NODE.call('getrawtransaction', d.get('txid', ''), True, NODE.call('getbestblockhash'))['confirmations'] if code == 200 else 0
            check_(f'{mode}: the spend sent and mined by the node', code == 200 and conf == 1, d.get('txid'))
            _, s = req('/api/state'); v = next((x for x in s['vaults'] if x['path'] == folder), None)
            check_(f'{mode}: the vault is spent, with the spend\'s block', bool(v) and v['status'] == 'spent' and bool(s['spend_mined'])
                   and s['spend_mined']['height'] == d.get('height'), s['spend_mined'])
        h = NODE.call('getblockcount'); req('/api/node', {'stop': True}); req('/api/node', {'start': True}); _, s = req('/api/state')
        check_('the node restarts on the same chain and wallet', (s['node'] or {}).get('height') == h and s['node']['balance'] > 1,
               f'block {h}')
    finally:
        stop_node(); node.stop(); srv.shutdown()
    print(f'\n{len(failed)} failed')
    return 1 if failed else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--port', type=int, default=0, help='the port on 127.0.0.1; any free one by default')
    ap.add_argument('--no-browser', action='store_true')
    ap.add_argument('--self-test', action='store_true')
    ap.add_argument('--legacy-level', default='124', choices=LEVELS['legacy'], help='the self-test\'s Legacy PQSB level')
    ap.add_argument('--segwit-level', default='64', choices=LEVELS['segwit'], help='the self-test\'s SegWit PQSB level')
    ap.add_argument('--watch-only', action='store_true', help='public-only COLDCARD Q companion mode')
    ap.add_argument('--watch-db', default=os.path.expanduser('~/.local/share/pqsb/watch-only.sqlite3'))
    ap.add_argument('--watch-consensus-verifier', help='absolute path to the public-transaction qsb_verify executable')
    for network in ('main', 'regtest'):
        ap.add_argument('--core-' + network + '-url')
        ap.add_argument('--core-' + network + '-cookie')
    a = ap.parse_args()
    if a.watch_only:
        if a.self_test:
            ap.error('--watch-only cannot invoke the secret-generating demo self-test')
        from qsb2.coldcard.web import serve
        from qsb2.coldcard.chain import CoreRPC
        from qsb2.rpc import cookie_path
        clients = {network: CoreRPC(network, getattr(a, 'core_' + network + '_cookie') or cookie_path(chain=network),
                                    getattr(a, 'core_' + network + '_url')) for network in ('main', 'regtest')}
        return serve(a.watch_db, clients, a.port, a.no_browser, verifier_path=a.watch_consensus_verifier)
    if a.self_test: sys.exit(self_test(a.legacy_level, a.segwit_level))
    STATE['bitcoin_bin'] = STATE['bitcoin_bin'] or str(saved().get('bitcoin_bin') or '')   # BITCOIN_BIN, or last run's folder
    open_latest()
    srv = ThreadingHTTPServer(('127.0.0.1', a.port), Handler)
    url = f'http://127.0.0.1:{srv.server_address[1]}/?t={TOKEN}'
    print(f'PQSB spend: {url}\nThe address holds a one-time token: keep it to yourself. Ctrl-C stops the page.', flush=True)
    if not a.no_browser: webbrowser.open(url)
    try: srv.serve_forever()
    except KeyboardInterrupt: pass


if __name__ == '__main__':
    main()
