# Watch-only chain observations

The companion's generic Core call capability is read-only and restricted to an explicit loopback HTTP endpoint and cookie file. It checks the selected chain and genesis hash. Its RPC allowlist contains block, chain and mempool reads; it cannot create Core wallets, generate addresses, sign or mine. Separate explicit methods perform `testmempoolaccept` and `sendrawtransaction`; the payment API admits only a previously reconciled and independently verified result, checks its returned txid, and permits automatic relay submission only for SegWit payments. Public vault scripts are reconstructed locally from imported public batches. No seed, scalar pool or PQSB signing capability is required by the store or scanner.

Observations are cached public data, not authority to disclose secrets. Scans start at genesis and advance in bounded chunks, retaining block hashes to detect reorganizations. Newly imported coverage invalidates observations. A complete scan requires the local node to be synchronized and the observed tip to remain stable through mempool collection. Pruned history, transport failures, mempool limits or races produce an explicit provisional/unavailable result. Previously observed balances are provisional on failure and available balance is zero. A successful later mempool observation may classify an absent transaction as dropped-or-unknown; absence alone is not proof of a conflict.

Funding allocation is independent of chain observation. Issuing an address consumes its public vault coordinate in the transactional store. An idempotent allocation request returns the same address. A funding reorganization, mempool eviction or unavailable node does not make that coordinate available again. Generation compare-and-swap prevents a scan made for old imported coverage from overwriting a newer wallet's observations. Callers must serialize scans per wallet; generation CAS does not order concurrent scans of the same generation.

## Deterministic regressions

From `pqai-btc-everything/implementation-app`, with the repository's supported Python dependencies installed:

```sh
python -m unittest discover -s tests/coldcard -p 'test_chain*.py' -v
```

The focused regression tests cover offline pending-balance preservation, a transaction disappearing during mempool retrieval, and a tip change during observation. These are deterministic fake-RPC tests, not consensus validation.

## Explicit isolated Bitcoin Core integration

Run separately; this is not a skipped unit test:

```sh
python tests/coldcard/regtest_watch.py --bitcoin-bin /absolute/path/to/bitcoin/bin
```

The directory must contain `bitcoind` and `bitcoin-cli`. Missing executables, node startup errors and failed assertions exit unsuccessfully. Tested with Bitcoin Core 32.1. Loopback bind permission is required.

The harness creates its own temporary datadir, selects regtest explicitly, disables listening, peer connections and DNS seeds, and binds RPC to loopback on an unused port. It never uses the default Bitcoin datadir. Only the harness creates a disposable ordinary Bitcoin faucet wallet and mines blocks. It imports the committed **public, intentionally compromised** regtest SegWit profile-64 fixture, allocates its address, sends 100,000 test satoshis, checks pending funding, mines confirmation, invalidates that funding block, and checks the restored pending balance. It verifies allocation cannot be recycled and that repeating the original request remains idempotent. It stops its node and checks that the last pending balance remains provisional and unavailable for spending, including persisted allocation recovery from a new Store instance.

A `finally` block stops only the process started by the harness, escalating to terminate/kill if RPC shutdown fails. Temporary node and store files are removed. No mainnet connection, physical device or real funds are involved.

This demonstrates public watch storage and actual Core funding observations. It does **not** demonstrate a Q-generated batch, PQSB signing, a PQSB spend, consensus verification of that spend, QR transport, physical-device behavior, or production authority history. Faucet private-key operations belong only to this optional test harness and must never be imported into application watch mode.

## Payment freshness and funding conflicts

Preparation requires complete observations checked within 120 seconds, a mature
confirmed input without a pending spender, an identical fully synchronized Core
tip, and fresh `gettxout` evidence including mempool spends. Complete funding
transaction bytes are independently hashed by the payment builder before any
reservation commits. A file may supply pruned bytes, but cannot supply unspent
status. Exact retries recover the original stored request without node access.

Verified external funding inputs are also tracked for conflicting spends, without
counting them as owned balance. Newly tracked inputs invalidate historical
coverage so an earlier confirmed competitor is not missed. Reorg/eviction status
updates never release the request or its target vault. A policy check is distinct
from consensus verification and does not broadcast; each submission is explicit.
