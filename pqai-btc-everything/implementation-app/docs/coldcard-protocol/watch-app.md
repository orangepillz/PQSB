# COLDCARD Q watch-only companion

This is an explicit mode of the existing `tools/pqsb_app.py` application. It
stores only imported public vault material, names, address allocation and chain
observations. Its HTTP routes cannot invoke the old demo's secret creation,
deposit keys, solver, signing or private-key Core wallet management. The ordinary
demo remains available separately; never use its secret workflows for hardware
wallet imports.

## Launch

Python 3.12 or later, standard library only. From implementation-app:

```sh
python tools/pqsb_app.py --watch-only --watch-db /absolute/path/public-wallets.sqlite3 \
  --core-regtest-url http://127.0.0.1:18443 --core-regtest-cookie /absolute/path/regtest/.cookie \
  --core-main-url http://127.0.0.1:8332 --core-main-cookie /absolute/path/main/.cookie
```

Omit overrides to use network-specific local Core defaults and cookie paths.
`--no-browser` prints the private local access URL without opening a browser;
`--port` chooses its loopback port. The database defaults to
`~/.local/share/pqsb/watch-only.sqlite3`. Do not copy an older database over a live
one; use public backup restoration. The server binds only to 127.0.0.1 and
requires its session token and expected Host header. Keep the access URL private.

RPC cookies stay in the backend, are read afresh for each call, and never enter
browser responses or public backups. Only literal loopback endpoints (or
localhost forced to loopback) are accepted; redirects and environment proxies
are not used. There is no external data-provider fallback. Mainnet reads need
an archival synchronized Core node for complete initial history. Mainnet
broadcast is not performed by this increment.

## Public wallet use

Import a version-1 Q public batch and name the wallet. Different wallets coexist
in one database. Verify the wallet identifier **and actual receiving address or
bare script on Q**. The seed-bound public tag distinguishes active passphrases,
but public metadata itself is not authentication. A hostile host can fabricate
internally consistent public data.

Receive consumes a finite imported coordinate atomically and displays funding
information. The browser retains an idempotent request identifier until delivery,
so retrying a lost response returns the same allocation. The server never
recycles issued addresses. Receive/change pool counts show remaining imported
material; import another Q batch to replenish. Existing coordinates merge only
if their complete public data agree. Global commitment/script collision checks
reject reused material. Indices remain decimal strings, including above 2^53.

Legacy displays its exact bare script instead of inventing an address. Its
nonstandard funding and accepting-miner requirements remain in force. Genuine
externally signed Legacy funding PSBTs and payment preparation are C2 work, not
a host deposit-key workaround.

Refresh advances a whole-block historical scan in 100-block chunks. While the
page remains open it requests further chunks until caught up or stopped. Pause
stops requesting chunks after the active one. Rescan starts coverage at genesis;
it never resets allocation. Large initial mainnet scans take substantial time
and store a hash checkpoint per block. The current implementation retains public
observations per wallet; no address index or txindex is required. Avoid multiple
application servers against the same database: allocation remains transactional,
but live scan scheduling is per process.

Confirmed/pending balances, UTXOs and transaction history are observations at the
displayed checked time. Incomplete coverage, IBD, pruning, RPC failure, a moving
tip or mempool limits mark them provisional and make observed available balance
zero. Cached views become stale after two minutes without another check. A
reorganization changes chain facts, never address allocation or Q disclosure
history. A mempool disappearance is dropped-or-unknown unless a competing spend
is observed. Multiple deposits to one vault are visible; they do not grant
multiple independent PQSB signing sessions.

Backup downloads a strict public JSON envelope. Restore merges without lowering
allocation floors and disables fresh allocation for every affected account,
including unseen subsequent batches under that account. This prevents an older
backup from asserting that an address was never issued. Create and verify a
new account on Q for fresh allocation. Old records remain available for chain
observation and identical allocation-response recovery. Public backup restoration
does not restore trusted Q signing history or permit another distinct spend.

## Validation and current limits

```
PYTHONPATH=. python -m unittest discover -s tests/coldcard -p 'test_*.py' -v
python tests/coldcard/vectors.py
python tests/coldcard/regtest_watch.py --bitcoin-bin /absolute/path/bitcoin/bin
npm ci --prefix tests/coldcard --ignore-scripts
CHROME_BIN=/absolute/path/to/chrome node tests/coldcard/browser_watch.cjs
```

The browser test uses pinned Playwright 1.58.2 and an installed Chrome, with
`PQSB_PYTHON` selecting the Python executable. It was run with Chrome
158.0.8127.108. `WATCH_SCREENSHOT` optionally records the mobile layout. The
Core test was run with verified Bitcoin Core 32.1, in its own temporary regtest
datadir and disposable faucet wallet; application mode never creates that wallet.

Tests cover concurrent allocation, real process crashes around commit, simulated
commit failure, stale restores, uint64 exhaustion, scan-generation races, deep
reorgs, pruning, mempool disappearance and offline pending balance preservation.
Actual HTTP tests put secret generators/solver/subprocess calls behind tripwires
and exercise watch actions; demo routes stay unavailable even with a valid token.
Headless Chrome exercises import, allocation, offline observation, backup,
restoration, reload persistence and narrow layout without JavaScript errors.

This increment does not yet deliver a Q-generated public batch, device signing,
PSBT payment preparation, two-way BBQr, or a consensus-validated PQSB spend. Those
remain explicit coordinated gates. No physical Q scanner or persistence test was
performed. See [storage](watch-storage.md), [chain](watch-chain.md) and
[the coordinated plan](plan.md).
