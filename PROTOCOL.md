# Signed finalized epoch feed v1

Each `{epoch}.json` is one JSON object with exactly `payload` and `signature`.
The signature is standard base64 Ed25519 over UTF-8 encoding of
`json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False)`.
This format uses Python JSON escaping (`ensure_ascii=True`), not arbitrary JSON
stringification. The pinned public key is base64 DER SubjectPublicKeyInfo.
Duplicate keys, floats, non-finite values, extra wire fields and oversized bodies
are rejected. Maximum document size is 2,000,000 bytes and maximum scored miners 4096.

`payload` has exactly:

- `schema`: `everyframe.validator.epoch.v1`.
- `artifact`: existing version-2 `epoch-value-cap-burn-v2` metadata, economics,
  and aggregate scoring window. No per-job `proofs` or `excluded` lists.
- `bindings`: exactly the scored miner IDs mapped to distinct SS58 hotkeys.
- `sourceHash`: SHA-256 of the original private sealed artifact's canonical JSON.
  This is a commitment, not proof that unpublished private evidence is correct.

The artifact binds network, netuid, genesis, epoch, period, block range and boundary
hashes. Testnet is strictly test/SN566; mainnet strictly finney/SN117. Mainnet also
includes owner-cut evidence, miner share, recycle/burn disposition,
and `accountingWindow: fixed-tempo-plus-one-v1`. These fixed accounting windows are
not represented as subnet-offset Yuma distribution epochs.

Three mainnet policies can be read without reinterpreting historical reports:

- No `minerSharePolicy`: the historical half-of-post-owner-cut calculation.
- `fixed-41-percent-v1`: the historical explicit `minerShare: "0.41"` policy.
- `chain-miner-emission-v1` uses public emission samples from finalized blocks.

Each window contains one sample per block in `[startBlock,endBlock)`, in order.
Without Gamma allocations the evidence keeps the historical
`everyframe.emission.samples.v1` schema and `[alphaOutRao, weights]` samples.
If any block has Gamma allocations, the schema is `everyframe.emission.samples.v2`.
Only those samples with allocations gain a third field, an ordered list of
`[targetNetuid, shareParts]` pairs with unique, strictly increasing target IDs.

The five weights `[burn,recycle,owner,validator,miner]` and all Gamma shares are
canonical decimal strings in u64::MAX parts. Their combined sum must equal
u64::MAX exactly. Both `SubnetEmissionWeights` and `SubnetGammaEmission` come
from the parent of the block supplying `SubnetAlphaOutEmission`. Validators
reconstruct and compare the full evidence at the finalized hashes. They use the
original miner slot directly, without rescaling it by the remaining base shares.
Missing or invalid evidence blocks signing.

Reconstruct each conservative miner credit as:
`floor(alphaOutRao * floor(minerParts * 2^32 / (2^64-1)) / 2^32)`.
This matches share truncation/integer flooring; an unobservable sub-rao component
of alpha-out is not invented. Sum the integer credits before USD valuation.
`emissionsAlpha` is the sum of the observed total alpha-out rates / 10^9.
`minerShare` is the exact effective fraction `sum(minerCredits)/sum(alphaOutRao)`;
the unchanged pool function therefore yields the reconstructed miner bucket.
A changing split/rate inside a window is weighted block by block, never
extrapolated from its closing scalar. Legacy owner-cut fields are retained as
compatibility metadata, not used to infer the new miner share.

Validators re-read all samples from finalized, genesis-checked chain storage,
in addition to checking the signed payload and boundary hashes. The pinned SDK
metadata and bounded `state_queryStorage` RPC reconstruct changed values. When
the endpoint explicitly disables that range RPC (method-not-found or the standard
unsafe-call policy), a bounded `state_queryStorageAt` point-batch path is used
with shared metadata. Pruned oldest state fails before fan-out. Transport,
authentication and rate-limit errors never trigger the point fallback. Mainnet
defaults to the official Finney archive endpoint; explicit RPC overrides remain
honored and must serve historical state. A window spanning a runtime codec change is deferred rather than decoded
under guessed metadata. An immutable private verification cache is bound to the
complete artifact and boundary hashes; doctor may read it but never creates it.
RPC failure, cancellation, mismatched samples or cache conflicts fail closed,
never become zero work or a trusted partial check. Work approvals and USD price
attribution still come from the trusted signed accounting publisher.

Historical reports are neither rewritten nor replayed. Upgrade the publisher,
owner and independent validators before enabling `--chain-emission-policy` in
the finalizer. v0.5.0 and older cannot read the new policy. Installing compatible
readers alone does not activate new reports or change chain emission settings.

Window fields: `version`, `policy`, `start`, `end`, `finalizedAt`, `scores`.
Scores contain `minerId`, integer `earningsMicrousd`, integer `surchargeMicrousd`,
and integer `jobs`. Price provenance permits only `source`, `observedAt`, `taoUsd`,
and `candleHash`. The publisher uses explicit allowlists at each level.

Scores represent eligible reviewed work recognized in this report; completion may
predate the window when review was delayed. The owner-side private sealed proof
journal prevents repeated recognition of a job or attempt. Pending reviews are
deferred, not counted as approved, and do not block unrelated finalized work.
Historical reports remain immutable; late work is recognized in a future report,
not by asking validators to submit stale reports. Private proof identifiers and
review status are not added to the public wire format.

Accounting is authenticated, not independently reconstructed. Validators recompute
the value-based cap/burn allocation locally with exact rational arithmetic, then
use the pinned Bittensor SDK's normalization. Current chain constraints may force a
defer; the validator never invents work or changes chain settings to fit the vector.

Accounting epoch numbers come from finalized chain head divided by `tempo+1`, minus one.
Scheduling slots instead use finalized `SubnetEpochIndex` and `LastEpochBlock`.
The v0.5.0 `chain-epoch-v3` scheduler uses an additional signed assignment at
the sibling `allocations/{chainEpoch}.json` endpoint, never a local backlog.
Legacy/fixed-41 reports remain compatible with their older readers; the opt-in
chain-emission policy specifically requires updated readers.

Assignment payload fields are exactly `schema`, `policy`, `network`, `netuid`,
`genesis`, `chainEpoch`, `chainEpochStart`, `chainEpochStartHash`,
`previousChainEpochStart`, `cutoffBlock`, `accountingEpoch`, `blocksPerEpoch`,
`mode` and `payloadHash`. Schema is `everyframe.validator.assignment.v1`, policy
is `epoch-start-accounting-v1`; envelope signing is identical to report signing.
Epoch starts and the previous start are read from finalized historical storage.
Cutoff is the current chain start; target is `cutoffBlock // blocksPerEpoch - 1`.
`signed_epoch` binds the full report payload hash. If the previous chain-start
cutoff targeted the same report, mode is `scheduled_reuse_burn` with a null report
hash: every validator computes the same verified owner-only burn instead of
reallocating that report. No validator-specific history participates in selection.

404 and transport failure wait, never stand in for a signed zero-work report.
Assignments and accepted report hashes are immutable locally. A report already
submitted under a prior policy cannot be replayed at cutover. Existing journals
and pending commitments remain authoritative for duplicate/uncertainty guards.
Finalized reveal and mechanism-step evidence are stored separately from transaction
finality and do not prove alpha settlement.
The complete payload hash (including bindings) is stored immutably;
even another valid signature cannot revise an already accepted epoch locally.
No discovery listing, mutable latest pointer, S3 login, or owner SSH is needed.

## Optional assignment v2

Version 0.6.0 readers also accept `everyframe.validator.assignment.v2` with policy
`epoch-start-accounting-burn-v2`. It retains every v1 field and adds exactly one
`burnSelection` object. Its finalized snapshot, full owner-coldkey candidate set,
seed and target are independently verified. Only unused allocation changes UID;
the signed accounting report format is unchanged. v1 records remain valid under
their original policy. See [the algorithm and activation protocol](BURN-ROTATION.md).

Readers persist the first verified v2 chain epoch and reject later legacy
assignments at or above that floor. Previously submitted journal entries retain
their selected identity for reveal and application checks. This selection is
publicly reproducible and is not a secrecy guarantee against weight copying.

## Missed-reward carry-forward

New public score totals can include a reviewed correction to prior earnings.
Original work is not recognized twice. Private source report hashes, recovery
assessments and claim reservations remain in the owner ledger, committed by
`sourceHash`, and are not leaked as job/payment evidence in the public projection.
External validators still trust the operator's aggregate accounting, not an
independent proof of the shortfall or a USD payout guarantee.

A correction is original eligible earnings minus rewards already received under
a finalized, all-validator review. An owner missed submission is insufficient.
Pending commitments and uncertain observations defer review. Corrections use
the future epoch's real remaining pool after current work; no old emission pool
is added, no historical signed report is changed, and insufficient capacity stays
outstanding. Sealing reserves a claim as in flight, not paid. A reviewed failed or
partial outcome reopens only its unpaid remainder; unreconciled claims never retry.

## Contest allocation (v0.7.0)

Assignment v3 (`epoch-start-contest-pool-v3`) explicitly separates unused allocation sent to a registered non-owner treasury wallet recipient. Reader consent, finalized identity checks, durable activation and no-downgrade requirements are specified in [TREASURY-WALLET.md](TREASURY-WALLET.md). This is not burned supply or proof of miner work. Legacy assignments and pending commitments keep their original interpretation.

## Treasury wallet rotation (v0.8.0)

Assignment v4 (`epoch-start-prize-pool-v4`) contains a `report-prize-pool-v1`
selection in `contestPool`. It commits to the sorted UIDs/hotkeys owned by the
accepted pool coldkey at the finalized epoch-start block, candidate hash/count,
report-derived seed and selected UID/hotkey. See [TREASURY-WALLET.md](TREASURY-WALLET.md).
Readers retain historical v3 support and reject a policy downgrade after v4.

## Release-pinned mainnet treasury (v0.8.4)

The Finney/SN117 treasury coldkey is bundled in `core/treasury.py`. A missing
local treasury consent file does not block the bundled recipient; an existing
explicit consent file or established policy pin must still match. Other chain
domains and non-default recipients retain explicit acceptance. This does not
change signed v4 fields, deterministic selection, chain verification, transaction
authorization, or the publisher's separate future-epoch activation gate.
