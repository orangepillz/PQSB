# Practical Quantum Safe Bitcoin

Practical, quantum safe Bitcoin transactions with SegWit support and mempool propagation.

## Introduction

QSB builds on Binohash to give one-time signatures for Bitcoin using existing Script instructions, without relying on
the hardness of elliptic-curve discrete logarithms. PQB reduces QSB's signing cost and script size.

Our construction is general: it captures QSB, Binohash and PQB as special cases. This shows their common structure
and gives a framework for the formal analysis of signing cost and security. This repository builds two new
instances: Legacy PQSB, which depends on legacy Bitcoin Script, and SegWit PQSB, which supports SegWit v0. They give
three improvements:

* **Faster signing.** At a 124-bit classical forgery target, Legacy PQSB requires about 2^28.7 expected signing
  trials. Thirty spends at that level took 0.8 s on average in the solver on one RTX 5090. On a MacBook M3 the
  estimate is about 26 s on its GPU, where five spends took 10 to 23 s, and 4 minutes in Python on its 8 cores.
  A spend at that level was mined on mainnet in block 978,560.
* **A tradeoff between signing time and forgery resistance.** Raising Legacy PQSB's forgery target to about 132
  bits requires about 2^35.2 signing trials: about 11 s expected on one RTX 5090, where three spends took 8 to 20 s.
  Legacy PQSB comes at seven levels, from 92 to 140 bits, and SegWit PQSB at six, from 64 to 95.
* **SegWit compatibility with mempool propagation.** SegWit PQSB fits the standard P2WSH relay limits, so any
  node relays its spends; QSB and PQB require nonstandard legacy Script. At an 80-bit classical forgery target it
  requires about 2^31.8 signing trials: under a second on one RTX 5090 and about 73 s on a MacBook M3's GPU. A spend
  at level 88 was mined on mainnet, as were three spends of the lock without pins that came before it.

The level tables below give each setting's figures, and [`docs/`](docs/) what was measured and what is estimated.
Computation costs are separate from Bitcoin transaction fees.

## Experimental software

**This is experimental software. Do not trust it with coins you cannot afford to lose.**

* Nothing here has been audited.
* The forgery figures rest on our security arguments and on the assumptions in [`docs/security.md`](docs/security.md).
  No proof has been machine-checked for these scripts.
* Legacy PQSB's list selections have no clamp; that every accepted spend selects the disclosed entries is an
  argument, tried by the tests, not a proof.
* A mistake in a script, in key generation, or in the handling of `lock.json` can lose the coins for good.
* Secrets are stored in plaintext in this demo, so it should not be used to secure large sums.

Run every step on regtest first, then lock a small amount.

## The locks and their levels

A level is the classical forgery work, in bits: a forger who holds the openings of one spend succeeds with chance at
most 2^-level a try. The signer's tries are the expected tries to find a spend.

**SegWit PQSB: the P2WSH lock with pins** ([`docs/pins.md`](docs/pins.md)). The spend is standard: any node relays it.

The table is a subset of the possible settings: a search over 7 to 10 positions, 1 to 6 pins and up to 127
commitments finds many layouts within P2WSH's limits, and these are some of those that need the fewest tries for
their level. Levels 87 and 95 use 8 positions and 6 pins: about a bit below 88 and 96, for a quarter of the tries.

| level | positions | commitments | pins | lengths of T | bytes | signer's tries | RTX 5090 | MacBook M3, GPU |
|---|---|---|---|---|---|---|---|---|
| 64 | 9 | 79 | 4 | 58, 8 × 59 | 1,985 | 2^15.79 | under a second | under a second |
| 72 | 9 | 79 | 4 | 57, 8 × 59 | 1,985 | 2^23.79 | under a second | under a second |
| 80 | 9 | 79 | 4 | 56, 8 × 59 | 1,985 | 2^31.79 | under a second | 73 s |
| 87 | 8 | 88 | 6 | 55, 7 × 59 | 2,176 | 2^37.79 | 59 s | 77 min |
| 88 | 9 | 79 | 4 | 55, 8 × 59 | 1,985 | 2^39.79 | 4 min | 5.2 hours |
| 95 | 8 | 88 | 6 | 55, 58, 6 × 59 | 2,176 | 2^45.79 | 4.2 hours | 14 days |

Every script has 201 operations. The forger's exact bounds are in [`docs/pins.md`](docs/pins.md). The
first SegWit PQSB, the P2WSH lock without pins ([`docs/p2wsh.md`](docs/p2wsh.md)), is no longer built.

**Legacy PQSB: the legacy lock with four components** ([`docs/legacy.md`](docs/legacy.md)). A nonce component and three
subset components over one list of secrets, each with its own vector of committed scalars. Both transactions are
nonstandard and go to a miner directly.

| level | D | list, openings | scalars | signer's tries | RTX 5090 | MacBook M3, GPU |
|---|---|---|---|---|---|---|
| 92 | 57, 57, 57, 57 | 206; 4, 4, 4 | 30, 37, 40, 43 | 2^19.80 | under a second | under a second |
| 100 | 56, 57, 57, 57 | 206; 4, 4, 4 | 30, 37, 40, 43 | 2^26.11 | under a second | 2 s |
| 108 | 56, 56, 57, 57 | 206; 4, 4, 4 | 30, 37, 40, 43 | 2^27.25 | under a second | 8 s |
| 116 | 56, 56, 56, 57 | 206; 4, 4, 4 | 30, 37, 40, 43 | 2^28.05 | under a second | 15 s |
| 124 | 56, 56, 56, 56 | 206; 4, 4, 4 | 30, 37, 40, 43 | 2^28.71 | under a second | 26 s |
| 132 | 55, 56, 56, 56 | 222; 4, 4, 4 | 48, 26, 26, 27 | 2^35.15 | 11 s | 19 min |
| 140 | 56, 56, 55, 55 | 230; 3, 4, 5 | 28, 29, 30, 28 | 2^41.27 | 17 min | 25 hours |

Every script has 198 or 199 operations and 9,987 to 10,000 bytes. The exact figures are in
[`docs/legacy.md`](docs/legacy.md).

The times are based on our benchmarks.

## Build

Python 3.12 or later, with no packages. For the rest:

```sh
solver/build.sh                           # the solver: the CPU build; with the SHA instructions (ARM, x86-64 with SHA-NI); on Apple silicon Metal; the GPU build where nvcc is found
(cd verifier && cargo build --release)    # Bitcoin Core's consensus library, for the checks; needs Rust and a C++ compiler
python3 tests/run.py                      # the quick tests, about a minute
python3 -m qsb2 count                     # every lock: bytes, operations, figures, times
python3 -m qsb2 legacy rate               # the legacy search's rates on this machine, and the time to sign each level
python3 -m qsb2 p2wsh rate                # the SegWit search's rate on this machine, and the time to sign each level
```

The spend commands run Bitcoin Core's consensus library on every spend before they write it, when `verifier/` is
built. Build it.

## How to spend

**From a local page.** `python3 tools/pqsb_app.py` walks through a spend in either mode, at the level you choose, with
the expected time to sign on the hardware you choose ([`docs/pqsb-app.md`](docs/pqsb-app.md)); `python3 tools/pqsb_cli.py`
asks the same steps in the terminal. The commands below do the same by hand.

**On regtest first.** With Bitcoin Core's `bitcoind` in `BITCOIN_BIN`, a demo builds a lock, funds it, finds the
spend, checks it and mines it on a private regtest node:

```sh
export BITCOIN_BIN=/path/to/bitcoin/bin
python3 -m qsb2 p2wsh demo --level 64 --real        # SegWit PQSB at its real lengths: a second on a CPU
python3 -m qsb2 legacy demo --level 124 --D 58     # Legacy PQSB at a low-work length: seconds
python3 -m qsb2 legacy demo --level 124 --D 56     # Legacy PQSB at its real lengths: seconds with the GPU build
python3 tests/run.py --regtest                      # every demo the tests run
```

**SegWit PQSB.**

```sh
python3 -m qsb2 p2wsh new lock.json --level 80      # prints the address to fund
# fund that address once, from any wallet; save the funding transaction's hex as fund.hex
python3 -m qsb2 p2wsh spend lock.json --outpoint TXID:VOUT --amount SATS --to ADDRESS --fee SATS --funding fund.hex
bitcoin-cli sendrawtransaction $(cat lock.spend.hex)
```

`spend` searches with the GPU build when there is one, then a CPU build with the SHA-256 instructions (ARM, or x86-64
with the SHA extensions), then the CPU build. The spend is about
1,060 vB (1,076 vB at levels 87 and 95) and standard, so any node relays it.

**Legacy PQSB.**

```sh
python3 -m qsb2 legacy new lock.json --level 124    # or another level of the table
python3 -m qsb2 legacy fundtx lock.json --input TXID:VOUT --input-sats S --value V --change ADDRESS --fee F > fund.unsigned.hex
bitcoin-cli signrawtransactionwithwallet $(cat fund.unsigned.hex)    # save the signed hex as fund.hex
python3 -m qsb2 legacy spend lock.json --funding fund.hex --to ADDRESS --fee F
```

An ordinary wallet cannot pay a bare script, so `fundtx` builds the funding transaction. It can also sign it with the
key of an ordinary P2WPKH output (`--key`, see [`docs/legacy.md`](docs/legacy.md)). The funding output holds the whole
script, about 10,000 bytes, so the funding transaction alone costs about 40,000 sats at 4 sat/vB. Both transactions
are nonstandard: send the funding and then the spend to a miner that takes nonstandard transactions. `spend` searches
with the solver when one is built (`--solver PATH`, or `--python` for the Python search), except the plain CPU build
`search_cpu` on a CPU with the SHA-256 instructions, where Python's hashlib uses them and the Python search is faster.
Levels up to 124 take minutes in Python or with a CPU build that has the SHA instructions; 132 and 140 need the GPU
build.

**Secrets and one use.** `lock.json` holds the secrets. It is written with mode 600; never commit it or send it. A
lock is spent once. The tools refuse a second, different spend, which would show more openings.

## Explorer

`python3 -m qsb2 scan` reads the blocks of your own Bitcoin Core node over RPC on localhost (cookie authentication, no
txindex), finds every PQSB transaction in both modes from block 978,243, classifies each by its script's layout and
level, checks every spend with the model and Bitcoin Core's consensus library, and writes `explorer/index.json`.
`--follow` keeps it running, and `--mempool` adds unconfirmed SegWit spends. `explorer/index.html` is a static page
that reads only that file. [`docs/explorer.md`](docs/explorer.md) has the node's setup, the service files, and how to
publish the page; `python3 tests/scan.py` tests it (end to end on regtest with `BITCOIN_BIN`).

## What has run

* SegWit PQSB, the lock with pins, at level 88: spent on mainnet in block 978,542 ([`docs/pins.md`](docs/pins.md));
  `python3 tests/pins.py` checks the spend from its two transactions. On regtest, at their real lengths: level 64
  with the CPU build; ten spends at level 80 and one at 88 with the GPU build on an RTX 5090; seven at level 80 on a
  MacBook M3's GPU, two of them with the faster Metal build, 75 and 78 s in the solver.
* The first version of SegWit PQSB, with 88 commitments and a clamp on the last index: spent on mainnet in blocks
  978,245 and 978,324 ([`docs/mainnet.md`](docs/mainnet.md)). `python3 -m qsb2 check-mainnet` checks both spends from
  public data. The lock without pins that followed it was spent at level 80 on mainnet in block 978,456
  ([`../implementation-main/docs/mainnet.md`](../implementation-main/docs/mainnet.md)), and on regtest at levels 64 to 80 ([`docs/p2wsh.md`](docs/p2wsh.md), [`docs/bench-macbook-metal.md`](docs/bench-macbook-metal.md)).
* Legacy PQSB at level 124 on mainnet: funded in block 978,535 and spent in block 978,560, both mined by MARA Pool
  ([`docs/mainnet.md`](docs/mainnet.md)); `python3 tests/run.py` checks the spend from its two transactions.
* Legacy PQSB at level 124, at its real lengths: found in Python on 4 cores in 97 s, accepted by Bitcoin Core's
  consensus library and mined on regtest. With the GPU build on an RTX 5090, 33 spends at level 124 (0.8 s on
  average in the solver) and three at level 132 (7.6 to 19.5 s), found, checked and mined on regtest. Level 140 has
  not been spent.

## Layout

| path | what it is |
|---|---|
| `qsb2/predicate.py` | the short-distance predicate and its ECDSA form; the correction delta; the chances of a try |
| `qsb2/p2wsh_pins.py` | SegWit PQSB, the P2WSH lock with pins, and its levels: script, picks and pins, the signer's choice, witness, lock files |
| `qsb2/p2wsh.py` | what SegWit PQSB builds on: key generation, the gates, digests, the signer's test and search; the P2WSH lock without pins |
| `qsb2/legacy_four.py` | Legacy PQSB and its levels: script, figures, search on every core, scriptSig |
| `qsb2/legacy_four_solver.py` | Legacy PQSB's jobs for the solver, modes 7 and 8, and its runs |
| `qsb2/estimates.py` | the rates measured before, and the time estimates from them |
| `qsb2/solver.py` | SegWit PQSB's jobs for the solver, and its runs |
| `qsb2/legacy.py` | what Legacy PQSB builds on: the spend transaction and its preimage, the dummy signatures, a model of the stack, the Python search workers, and the cut digests of the solver's jobs |
| `qsb2/model.py` | a model of every script with Bitcoin's consensus limits, as a second check |
| `qsb2/check.py` | Bitcoin Core's consensus library through `verifier/`, and a regtest node |
| `qsb2/ecc.py`, `script.py`, `tx.py` | secp256k1 and ECDSA, Script, transactions and their two digests, addresses |
| `qsb2/cli.py` | the commands of `python3 -m qsb2` |
| `qsb2/scan.py`, `qsb2/rpc.py` | the explorer's scanner, and its RPC client for your own node ([`docs/explorer.md`](docs/explorer.md)) |
| `explorer/index.html` | the explorer's static page; the scanner writes `index.json` beside it |
| `solver/` | the search kernels: CUDA and CPU builds of one source, and a Metal build for Apple silicon (`search.metal`) |
| `verifier/` | a Rust check through libbitcoinconsensus |
| `mainnet/` | the fundings and the spends on mainnet, of both modes, as hex |
| `docs/` | [`pins.md`](docs/pins.md), [`p2wsh.md`](docs/p2wsh.md), [`legacy.md`](docs/legacy.md), [`security.md`](docs/security.md), [`mainnet.md`](docs/mainnet.md) |
| `tests/run.py`, `tests/pins.py`, `tests/scan.py` | the tests; `tests/scan.py` is the explorer's |

## Terms

The terms: an opening, its commitment, a position, the short signature T and its exact length D, the
signer and the forger; for Legacy PQSB, component 0, the nonce component, and the subset components 1, 2 and 3. The solver's
source calls a position a gate and the commitments a pool.

## What is checked, and what is not

* Every script: within 201 operations and 10,000 bytes, at its expected byte and operation counts. The P2WSH
  scripts of the mainnet spends are rebuilt byte for byte from their commitments and keys.
* The figures, recomputed from the formulas: the correction delta, the forger's bound, the signer's tries, and the
  legacy rows. `python3 -m qsb2 count`.
* Spends of every lock: accepted by Bitcoin Core's consensus library and a model of the script, refused when
  changed, and mined on regtest.
* Not here: machine-checked proofs. A quantum attacker's search is not counted in the figures.

## COLDCARD Q watch-only companion

Run `python tools/pqsb_app.py --watch-only` for the separate public-only mode:
multiple named wallets, finite public batch import, transactional receive/change
allocation, public backup/restore, and local Core balances/history. Follow the
[launch and recovery guide](docs/coldcard-protocol/watch-app.md).

The [shared protocol and plan](docs/coldcard-protocol/README.md) specify
deterministic recovery and genuine PSBT/BBQr requests. Device signing and the
payment transport remain coordinated follow-up work. The original demo mode
still creates and uses secrets; do not use it for hardware wallet records.
Never fund the intentionally compromised test fixtures with real value.
