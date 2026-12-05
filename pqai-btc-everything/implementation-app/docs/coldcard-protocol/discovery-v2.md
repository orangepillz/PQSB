# Public v2 discovery transport and finite coverage

The Q derives public batches from its active BIP39 context. The companion never
receives seed material, scalar pools, auxiliary secrets or solver jobs. This
protocol discovers public vaults; it never restores signing authority.

## Request wire contract

A discovery request is UTF-8 JSON, at most **2048 bytes**, with exactly these
fields (duplicate keys and non-JSON numbers are invalid):

```json
{"format":"coldcard-pqsb-discovery-request","version":2,"network":"regtest","construction":"segwit-pins","profile":64,"account_index":"0","role":"receive","start":"0","count":4}
```

Network/construction/profile must belong to the published tables. `account_index`
is a canonical decimal uint32 string, `start` a canonical decimal uint64 string,
and `count` an integer 1..64, excluding booleans. The exclusive end must not exceed
2^64. Role is `receive` or `change`. Unknown fields, padding conventions, negative
values, exponent strings and leading zeros are rejected. The device validates
this untrusted request before deriving any material. It grants no authority.

Request files use JSON; QR requests use BBQr **J**, including single frames.
The format discriminator prevents confusing a request with a public-wallet batch.
Public response batches retain `coldcard-pqsb-public`, with both versions 2 and
required `purpose: "discovery"`. Explicit recovery/bulk imports quarantine their
wallets even if a supplied batch claims `purpose: "allocated"`.
MicroSD bulk responses use NDJSON: one complete bounded public batch per line,
preferably one vault per line to bound device heap. Each line is at most 2 MiB
excluding its terminating LF. No secret fixture format is accepted. Browser bulk
imports allow 64 MiB per file and at most 4096 batches; larger exports must split
into files. Import commits each line independently, preserves earlier lines after
failure/cancel, and is idempotent. Retrying the file safely resumes progress.

HTTP discovery endpoints are `/api/watch/discovery/plan` (explicit rectangle),
`/api/watch/discovery/request` (validated J bytes) and
`/api/watch/discovery/import` (one validated v2 batch). All require the existing
local app token. The streaming browser submits bounded individual lines rather
than buffering the full export into one HTTP body. No credentials enter these
public files. The Python `discovery.import_stream` API also uses bounded readline.

## Enumeration and stopping

Initial preview: account 0, both roles, indexes 0..3, all 13 profiles on the
explicitly selected network. Full supported ordinary-range sweep: accounts
0..7, indexes 0..15, both roles and all profiles: **3328 vaults per network**.
The v2 ordinary allocation policy must stay within this documented range, allocate
sequentially and never silently skip indexes. This companion does not implement
or grant that allocation authority. Firmware must enforce it if/when introduced.

Empty gaps do not stop a full sweep. Allocated-but-unfunded indexes cannot be
inferred from chain history and count toward the range. The current planner
produces at most 208 independent interval requests; each covers one account,
construction, profile and role. Users can explicitly extend account/index ranges,
up to eight consecutive accounts and 64 indexes per request-plan rectangle,
including sparse indexes outside the ordinary range. Each request is independently
cancellable and repeatable. Public files can preserve cursors for convenience but
are not required for recovery: start again with the documented enumeration.

Coverage is computed only from validated imported coordinates, with separate
inclusive ranges for receive and change. Missing intervals are not filled by a
request, scan button, gap heuristic or host claim. Coverage also reports wallet
generation, chain status and scanned/tip heights. Importing new coordinates
invalidates stale observations; complete chain history applies only to the current
imported generation. Neither imported nor chain-complete coverage proves absence
of funds beyond those ranges. The existing Core scanner reads whole blocks from
genesis and requires archival availability; a new imported range currently
requires rescanning history. No txindex, wallet RPC or external explorer is used.

Batch purpose is not part of mathematical wallet identity and is never trusted
as signing authority. Ordinary `allocated` imports support finite new-wallet
receiving only until that wallet has been quarantined. Quarantine is permanent
per v2 wallet ID, avoiding collisions between unrelated seeds at account zero.

Public backups preserve convenient metadata but cannot prove no prior signing.
Restoring a backup remains allocation-quarantined. The existing bounded backup
format can be smaller than a full large discovery corpus; retain split public
NDJSON exports or simply regenerate them from Q. Neither is a required recovery
secret or prerequisite to repeat seed-only discovery.

## Practical replacement workflow

The following Q bulk-sweep controls are **implemented in an isolated firmware
integration draft, not yet available in the reviewed/released firmware**. Do not
assume companion support enables these device controls or restores authority.

1. Restore the BIP39 words and exact passphrase on Q; select the intended network.
   For a small preview, use this companion's planner with account 0, both roles,
   indexes 0..3 and all profiles. Transfer individual validated JSON requests by
   microSD or BBQr J, review them on Q, and import the public responses. A preview
   is a convenience check, never a gap-based stopping rule.
2. For broad recovery, the planned Q **Full finite microSD sweep** generates all
   208 intervals on demand and writes one NDJSON file containing 3,328 public
   vaults. A single fresh primary-PIN discovery session covers the sweep; source,
   context and epoch remain checked before each public write. The trusted device
   gate freezes future allocation when original provenance exists. Missing
   history never becomes signing authority. No host-supplied secrets are used.
3. Import the NDJSON using the companion's streaming recovery importer, then scan
   the configured archival local Core. Inspect exact imported receive/change
   ranges and chain freshness. Empty preview results or intermediate gaps do not
   justify stopping the finite sweep. Repeat separately on another intended
   network; explicitly extend targeted ranges when needed.
4. Cancel on Q to retain a verified public prefix. After file readback, the draft
   emits a public JSON checkpoint containing only format
   `coldcard-pqsb-discovery-checkpoint`, version 2, network and canonical decimal
   `next` cursor 0..3328. **Resume public sweep** validates this bounded untrusted
   cursor, shows the skipped prefix and requires a new PIN session. Import every
   retained NDJSON file, including earlier prefixes. The checkpoint is not seed
   identity, authenticated coverage or authority. An edited/stale cursor can skip
   funds; restart from zero whenever earlier files are uncertain. Duplicate
   imports are safe. After power loss, reuse the last verified checkpoint or
   restart; an unverified partial write creates no completion checkpoint.

Completing this workflow covers only the stated finite range. It does not prove
absence of funds at higher/sparse accounts or indexes, nor prove that a prior
signature was never disclosed. Version 1 remains metadata-dependent: retain its
original public account metadata; the v2 sweep cannot enumerate v1 namespaces.

## Costs and tests

A measured isolated Core 32.1 regtest run imported 104 wallets / 3,328 public
vaults in 79.289 seconds, scanned 102 blocks in 13.342 seconds across 13 bounded
rounds, and fetched exactly 102 block bodies with 10,506 cache hits. Reopening the
SQLite database resumed in 0.783 seconds with no new body fetches; a funding-block
reorg also passed. These small-chain measurements do not establish mainnet costs.
Reproduce using a full Q public regtest sweep (no secret inputs):

```sh
python tests/coldcard/regtest_discovery.py \
  --bitcoin-bin /absolute/path/bitcoin/bin \
  --public-ndjson /absolute/path/pqsb-sweep.ndjson \
  --evidence /absolute/path/discovery-regtest-evidence.json
```

The benchmark creates and stops its own isolated regtest node and never spends.
Its coinbase fixtures deliberately fund a public vault repeatedly for observation
testing; that is not the supported ordinary one-time funding workflow.

Core RPC connections are reused within each worker thread, with refreshed cookie
authentication on every request. Errors close that thread's connection. An
idempotent read retries a transport failure once to recover a socket closed during
a long signing session; transaction submission is never automatically retried.
This avoids exhausting host TCP source ports during broad scans. Aggregate
completion becomes refresh-required when its covered wallet generations change,
another recovery wallet is imported, or its oldest observation exceeds 120 seconds.
The selected wallet's balances and coverage refresh as the bulk job progresses.

A full measured sweep on the development host's actual native MicroPython binary
with a **512 KiB heap** generated all 3,328 public vaults across 208 intervals in
**202,220 ms**, producing **35,378,528 bytes** (about 35.4 MB). Public file and
checkpoint readback passed; the actual companion strictly validated every batch,
including discovery purpose. Final live heap was 143,584 bytes allocated and
374,560 free, not peak usage or loaded-Q-UI memory. UI, SD and session checks in
this throughput test were modeled; separate tests exercise the draft authority
policy. These are **host simulator measurements, not physical-Q performance or
flash/SD durability evidence**. Firmware menu integration and combined loaded-UI
validation remain pending.

Use streaming microSD for broad sweeps; this file fits the companion's 64 MiB /
4096-batch import limits. QR is practical for small intervals. The earlier
per-profile frame-size estimate implied about 5.4 hours of ideal V15/250ms QR
frame dwell for the full sweep, before retries; that is not measured optical
throughput. Mainnet whole-block scan cost is not established by these tests.

Tests cover both versions and every profile/network, wrong passphrase/network
separation, canonical account encoding, bounded requests, overflow, streamed
partial import/retry, exact coverage, quarantine and v2 no-change PSBTs. Browser
tests decode actual request QR pixels and exercise streaming import/reload. Draft
sweep tests cover all coordinates, one-session iteration, grant expiry,
cancellation and bounded resume. They do not establish replacement-Q signing
safety or physical optical reliability.


## Companion batch chain scan

After importing public recovery files, select their network and choose **Scan /
resume all recovered wallets**. The companion selects up to 104 quarantined v2
wallets / 3,328 vaults on that network and runs bounded rounds automatically.
Cancel retains per-wallet observations; resume or restart continues saved
checkpoints. New imports invalidate generation coverage; restart the job to
include new wallets. Separate wallet scans cannot overlap the selected batch.
Only one batch worker per supported network runs at a time. Missing/pruned Core
history, synchronization, cache limits or no progress pause the operation with
an explicit status. They never create empty/current coverage.

Within a round, immutable block/transaction bodies are fetched once and reused
from bounded temporary files (256 MiB total, 32 MiB/item). Network/genesis,
height-to-hash mapping, tip/synchronization and mempool membership remain live
RPC reads. Wallet processing and observation generation-CAS remain independent;
completion requires unchanged generations, one live common tip and fresh
observations. Cancellation removes temporary files, not persisted public history.

This reduces repeated RPC body downloads and removes 104 manual scan operations;
**it does not eliminate 104 wallet-specific parses or checkpoint persistence**.
The current design still stores full checkpoint arrays per wallet and rewrites
those observations in each round. At mainnet scale that can mean multiple GB of
stored checkpoints and very large cumulative database writes. Full mainnet
recovery performance is not established; a shared network checkpoint/transaction
dispatch design may be needed before calling that workload practical. Small
regtest and browser fixtures demonstrate behavior, not mainnet throughput.
