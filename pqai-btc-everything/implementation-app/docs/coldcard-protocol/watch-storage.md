# Public watch-wallet storage and request lifecycle

`qsb2.coldcard.store.Store(path)` persists public C0 batches, labels, allocation records and scanner observations in a local SQLite database. It does not load private keys, generate secrets, invoke Core wallet RPCs or authorize PQSB signing. New account imports require the app's explicit user verification on Q; this storage API cannot authenticate account provenance or Q history.

## Public API

- `import_batch(raw, label='')` accepts C0 JSON bytes/text and returns wallet detail. Reimport preserves the existing label and states; use `rename` to change a label.
- `wallets()` returns wallet details; `wallet(wallet_id)` and `snapshot(wallet_id)` return one consistent detail snapshot.
- `allocate(wallet_id, role, request_id)` commits an allocation and returns `{wallet_id, request_id, role, index, script, script_pubkey, address}`. Indices and scripts use C0's decimal-string/hex representations. A request identifier is 1–128 ASCII letters, digits, underscores or hyphens. Callers should generate a fresh UUID per intentional allocation and retain it across retries.
- `rename(wallet_id, label)` returns updated detail. Labels are at most 200 characters and exclude control characters.
- `backup()` returns a strict public JSON envelope as UTF-8 bytes. `restore(raw)` merges it transactionally and returns `{wallets: count, allocation_disabled: [wallet_id, ...]}` for the explicitly restored wallets. Other wallets sharing their account coordinates are also disabled.
- `save_observation(wallet_id, generation, observation)` stores an internal scanner dictionary only if the supplied generation is current, returning a boolean. `clear_observation(wallet_id)` removes it and increments generation to invalidate in-flight scans.

A detail/snapshot contains immutable `version`, `derivation_version`, `network`, `construction`, `profile`, `account`, `wallet_tag`, `wallet_id`, plus `label`, `generation`, `allocation_disabled`, `vaults` and `observation`. Each vault has all C0 fields plus `state` (`available`, `issued`, `reserved`, or `quarantined`) and locally reconstructed `script`, `script_pubkey`, `address`. Legacy address is null. Observations are internal and can include a large whole-chain checkpoint history; the HTTP layer must return only its public view rather than the internal cache. They are never included in backups.

## Transactions and import consistency

Each operation uses a fresh connection, permitting threaded callers. Writes use `BEGIN IMMEDIATE`, WAL, `synchronous=FULL`, foreign keys and a five-second busy timeout. Database creation enforces mode 0600 and refuses a symlink where the platform supports `O_NOFOLLOW`; SQLite owns its WAL/SHM sidecars. SQLite failures return a generic retry error without database paths or underlying error contents. Allocation results escape the transaction context only after commit succeeds.

Imports validate C0's exact schema, limits, wallet tag/identity, point, commitment lengths, scripts and duplicate rules. Canonical batches are immutable and deduplicated by SHA256. Across batches, repeated coordinates require identical public fields; any conflict aborts the entire transaction. Commitments are globally unique across vault owners, and exact scriptPubKeys are unique per network. Overlapping identical imports are idempotent; they never lower allocation state. New coordinates increment the wallet's generation once per imported batch and delete its observation. Reimports with no new coordinates leave generation and observations intact.

Indices are eight-byte big-endian BLOBs for numeric uint64 ordering. Allocation floors are decimal strings and can represent the terminal value 2^64. The allocator chooses the lowest available index at or above the role's floor, permanently marks it issued, advances the floor and stores the exact response atomically. There is no release/recycle operation. Importing a lower index later quarantines it. Allocating uint64 max exhausts that role without wrapping. Reusing a request ID with different wallet or role fails; a matching retry returns the previously committed response even after restart, cache changes or restoration. That replay redisplays an old address and does not allocate a new vault or authorize signing.

No commit guarantees survival of physical storage faults or malicious database rollback. The tests exercise process interruption and SQLite transaction errors, not hardware power-failure behavior. Do not copy a live database file independently of its WAL.

## Public backup envelope and conservative restoration

The envelope has exactly `format="coldcard-pqsb-watch-backup"`, integer `version=2`, and `wallets` (version 1 remains accepted). Each wallet record has exactly `wallet_id`, `label`, `batches` (ordinary C0 objects), `floors` (receive/change decimal strings), `retired` (role/index records) and `allocations` (request_id/role/index records), plus version-2 `payments` and `fundings` arrays. Each request contains its immutable intent, checked summary, original PSBT, state and optional finalized public PSBT/transaction. It contains no RPC credentials, tokens, chain observations, arbitrary extension metadata or secret fields. Backup takes a consistent read transaction; the file-writing caller is responsible for a private temporary file, flush/fsync and atomic rename as appropriate for its platform. Restore rejects duplicate JSON keys, unknown fields, oversized input above 32 MiB, inconsistent public data, invalid coordinates and conflicting allocation requests. Public backups are not authenticated and cannot prove freshness.

Every account coordinate touched by restore is permanently allocation-disabled in this database, including other wallet identities sharing that coordinate. Previously available vaults become quarantined; existing issued vaults stay issued. A fresh restore quarantines all imported vaults, including records previously marked issued. Prior recorded request IDs remain usable solely to redisplay their exact old allocation response. Imported unseen batches, another profile, another network or another wallet tag cannot bypass the account block. A genuinely new account verified on Q is required for new allocation. There is deliberately no “unlock restored account” API.

Merge preserves live labels, issued records and the maximum of live/backup floors and known retired/allocated indices plus one. Any failure rolls back public imports, account blocking and state updates together. A fresh restore adopts the backed-up label. Host restoration does not recover a trusted Q disclosure ledger, prove a vault was never disclosed, or permit restored signing. Silent rollback by replacing the database with an old copy is outside this local store's detection capability; coordination with Q remains necessary.

## Scanner handoff and validation

Scanner workers read `snapshot`, record its generation, reconstruct coverage for that immutable set, then call `save_observation`. New vault imports and explicit observation clearing reject stale saves by generation comparison. Allocation/label changes do not change the watched script set. The scanner is responsible for genesis verification, reorgs, pruning, coverage completeness and no-credential public views; the store treats observations as internal derived cache.

Tests cover import conflicts and rollback, global collisions, overlapping batches, uint64 ordering/exhaustion, multi-threaded unique allocation and matching retries, preserved responses after process exit, interruption during an uncommitted allocation, commit failure/disk-full simulation, sanitized busy errors, strict backup parsing, fresh and stale restore quarantine, same-account bypass rejection, retained high-water marks and observation generation rejection. They use public fixtures or synthetic commitments that must never be funded.

## Payment and external funding requests

`prepare_payment` atomically retires the selected input vault, allocates optional
fresh change, and stores the exact PSBT and intent. Uniqueness is per vault,
not merely per outpoint. The same request ID returns the exact original only
when its full intent matches; it can be retried without Core access. Failed
preparation rolls back all reservations. Cancellation never frees input/change.
`prepare_funding` similarly reserves a Legacy target and an ordinary external
signer's PSBT. No signing keys or secret-bearing solver jobs enter these APIs.

Result acceptance compares P/T bytes with the selected original, bounds nonce
changes for PQSB payments, and invokes an explicitly configured public consensus
verifier. Failed or missing verification does not persist a result. Verified
results are immutable and exact retries are idempotent. Later broadcast,
confirmation, conflict or reorg state changes never clear the result or its
reservation. Browser camera state is transient and cannot release authority.

Backup restoration checks each original, intent, summary and saved final bytes;
it clears imported verification/chain claims. Saved results require fresh
reconciliation and consensus verification through `reverify_saved_result` or
`reverify_saved_funding` before export. A live verified result is not overwritten
by stale imported data. Whole-account allocation quarantine remains in force.

Positive chain evidence also permanently retires a coordinate: observation saves
mark owned outputs reserved, including pending or later orphaned deposits. Cache
clearing, imports and reorganizations cannot make those targets fresh again.
Database migration 3 applies this retirement to existing cached observations.
Legacy funding selects only an available target; use that form before generic
Receive allocation. This conservative host rule prevents another deposit to a
known one-time vault and does not grant or revoke device signing authority.
