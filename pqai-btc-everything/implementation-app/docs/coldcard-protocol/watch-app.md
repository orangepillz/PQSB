# PQSB hardware-wallet mode

The existing `tools/pqsb_app.py` application has **Software wallet** and
**Hardware wallet** modes with shared navigation, styling and help. Use the mode
links at the top to switch without restarting the app. `--watch-only` selects
Hardware wallet as the opening screen; it is no longer a separate application.
Hardware wallet mode is watch-only. It
stores only imported public vault material, names, address allocation and chain
observations, immutable PSBT requests and verified final transactions. Its HTTP routes cannot invoke the old demo's secret creation,
deposit keys, solver, signing or private-key Core wallet management. Software wallet retains the original on-computer workflow and clearly labels its
plaintext secret storage. Modes keep separate wallets, storage and API tokens;
switching does not convert or copy wallets. Software state is loaded on first
explicit navigation to that mode. Never enter hardware-wallet secrets in either
mode. A compatible device must implement the documented PQSB protocol; the UI
is vendor-neutral, not a promise of support by every existing device.

Internal module names remain implementation details. The sole supported contract is enumerable PQSB v1.

## Launch

Python 3.12 or later, standard library only. From implementation-app:

```sh
python tools/pqsb_app.py --watch-only --watch-db /absolute/path/public-wallets.sqlite3 \
  --core-regtest-url http://127.0.0.1:18443 --core-regtest-cookie /absolute/path/regtest/.cookie \
  --core-main-url http://127.0.0.1:8332 --core-main-cookie /absolute/path/main/.cookie \
  --watch-consensus-verifier /absolute/path/qsb_verify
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
broadcast is supported only by an explicit user action on a verified SegWit payment; automated validation never broadcasts mainnet.

## Public wallet use

Import a Q public batch and name the wallet. Both `version` and
`derivation_version` must match: integer 1 for the sole enumerable contract; purpose is mandatory.
For replacement recovery, use [v1 discovery](discovery-v1.md); discovery imports
cannot replenish a fresh allocation pool. Different wallets coexist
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
nonstandard funding and accepting-miner requirements remain in force. Use the Legacy funding form to select its own fresh pool entry before allocating it through Receive. Already issued, reserved or previously observed funded vaults cannot be new funding targets. Observed use stays retired across rescans and reorganizations. The Legacy funding form builds a genuine ordinary PSBT from an unsigned external input template, complete previous transactions, a target amount, fee and external change address. Its outputs are replaced with the exact bare vault script and requested external change. Ordinary funding inputs are limited to P2PKH or native P2WPKH, which the pinned verifier fully supports. Sign and finalize it externally, then import finalized PSBT or raw transaction bytes. The companion has no deposit private key and no partial-signature finalizer. Verified Legacy funding and spends are exported for a separate accepting-miner workflow; the app never automatically submits them to ordinary relay.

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
backup from asserting that an address was never issued. Fresh allocation requires an original Q with valid creation provenance and
trusted history, subject to its sequential account and lifetime vault bounds.
A replacement or restored Q cannot obtain authority by creating another account. Old records remain available for chain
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

The native F4 fixtures and later full Q simulator/browser/Core acceptance passed
for both constructions; exact versions and scope are in [delivery.md](delivery.md).
No physical Q scanner or persistence test was performed. See [transport](transport.md),
[storage](watch-storage.md), [chain](watch-chain.md) and [the coordinated plan](plan.md).

## Preparing and returning payments

Refresh complete history, select one mature confirmed vault, and enter recipient,
amount and fee in satoshis. Optional change consumes a fresh imported change vault
in the same database transaction as request creation. Cancellation never releases
either reservation. One vault supports one distinct request, even if multiple
payments were sent to its script. A pruned funding transaction may be supplied as
a file, but does not replace current local Core evidence that the input is unspent.

Display the unsigned PSBT as BBQr type P, including single-frame payloads. Adjust
density/speed, pause or cancel; `.psbt` download remains available. Select the
original request before scanning the Q result (P or T) or uploading it. Public
batch camera imports use J. Camera access requires browser permission and a
secure local origin. Cancelling or switching wallets stops capture and discards
incomplete frames. No vendor code is fetched from a CDN.

`--watch-consensus-verifier` must name an absolute executable path to the pinned
reference `qsb_verify` binary (build with `cargo build --release --locked` in
`verifier/`). It receives only public script, amount, finalized transaction and
input index. A result is persisted as verified only after reconciliation with
the immutable original and successful independent script execution. Missing or
failed verification prevents result export and broadcast. Both P and T exports
are available after verification. Core acceptance is a separate policy check;
only the explicit broadcast button submits a verified SegWit payment.

Backup version 1 includes requests and final public bytes. Restore retains
reservations but clears trusted verification and chain status. Select a restored
request and use **Reverify restored result** before exporting or submitting it.
This verifies the saved result; it never grants permission for a new Q disclosure.
Mempool eviction or a reorg can change a request's observed state back to
authorized or conflicted, but cannot recycle its input/change allocation.

Additional checks:

```sh
python tests/coldcard/test_payment.py --consensus-verifier /absolute/path/qsb_verify
node tests/coldcard/browser_transport.cjs
PQSB_CONSENSUS_VERIFIER=/absolute/path/qsb_verify node tests/coldcard/browser_payment.cjs
```

The payment browser test uses public F4 fixtures, rendered QR decoding, camera
video input, the real verifier and restart persistence. Its Core is synthetic;
it does not establish mempool acceptance or mining. The transport test covers
malformed frames, bounded decompression, interruption and camera cleanup.

## Public backup schema

The public backup format is `pqsb-watch-backup`, version 1. Payment and funding
request/result fields are mandatory. Restore remains conservative about authority
and requires independent verification of saved transaction results before broadcast.
