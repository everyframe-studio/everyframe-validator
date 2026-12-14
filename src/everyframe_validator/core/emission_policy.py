"""Reconstructable, chain-derived miner budgets for Etao (runtime v480+).

Each sample uses block b's observed integer alpha-out rate and b-1's vector:
coinbase runs before block b's extrinsics. Mirror U96F32 share truncation and
integer credit flooring; never round a budget up. If alpha-out itself had
sub-rao precision, its observable integer rate gives a conservative budget.
Historical legacy/fixed-41 reports retain their original policy unchanged.
"""
import asyncio
from fractions import Fraction
import re

CHAIN_SHARE_POLICY = 'chain-miner-emission-v1'
EVIDENCE_SCHEMA = 'everyframe.emission.samples.v1'
GAMMA_SCHEMA = 'everyframe.emission.samples.v2'
GAMMA_STORAGE = 'SubnetGammaEmission'
WEIGHT_ONE = (1 << 64) - 1
FIXED_ONE = 1 << 32
MAX_SAMPLES = 1000
DECIMAL = re.compile(r'0|[1-9][0-9]{0,19}')


def gamma_total(shares):
    """Gamma is separate storage, in the same u64::MAX units as the vector."""
    if not isinstance(shares, list) or not shares:
        raise ValueError('invalid_gamma_emission')
    total, previous = 0, -1
    for entry in shares:
        if not isinstance(entry, list) or len(entry) != 2:
            raise ValueError('invalid_gamma_emission')
        target, raw = entry
        if (type(target) is not int or not previous < target <= 65535
                or not isinstance(raw, str) or not DECIMAL.fullmatch(raw)
                or not 0 < int(raw) <= WEIGHT_ONE):
            raise ValueError('invalid_gamma_emission')
        previous = target
        total += int(raw)
    return total


def parse_weights(value, gamma=None):
    if (not isinstance(value, list) or len(value) != 5 or any(
            not isinstance(v, str) or not DECIMAL.fullmatch(v) or int(v) > WEIGHT_ONE
            for v in value)):
        raise ValueError('invalid_emission_weight_vector')
    weights = [int(v) for v in value]
    extra = 0 if gamma is None else gamma_total(gamma)
    if (sum(weights) + extra != WEIGHT_ONE or weights[0] or weights[1]
            or weights[2] > WEIGHT_ONE * 33 // 100
            or weights[3] > WEIGHT_ONE // 2
            or weights[4] < WEIGHT_ONE * 33 // 100):
        raise ValueError('unsupported_emission_weight_vector')
    return weights


def credit_rao(alpha_out, weights):
    if type(alpha_out) is not int or not 0 <= alpha_out <= WEIGHT_ONE:
        raise ValueError('invalid_alpha_out_sample')
    # U96F32 division first, then multiplication, then the integer balance cast.
    return alpha_out * (weights[4] * FIXED_ONE // WEIGHT_ONE) // FIXED_ONE


def summarize(evidence, period):
    if (not isinstance(evidence, dict) or set(evidence) != {'schema', 'samples'}
            or evidence['schema'] not in (EVIDENCE_SCHEMA, GAMMA_SCHEMA) or type(period) is not int
            or not 2 <= period <= MAX_SAMPLES or not isinstance(evidence['samples'], list)
            or len(evidence['samples']) != period):
        raise ValueError('invalid_emission_evidence')
    total, miner = 0, 0
    has_gamma = False
    for sample in evidence['samples']:
        if not isinstance(sample, list) or len(sample) not in (2, 3):
            raise ValueError('invalid_emission_sample')
        rate, raw = sample[:2]
        if len(sample) == 3:
            if sample[2] is None:
                raise ValueError('invalid_gamma_emission')
            has_gamma = True
        weights = parse_weights(raw, sample[2] if len(sample) == 3 else None)
        miner += credit_rao(rate, weights)
        total += rate
    if has_gamma != (evidence['schema'] == GAMMA_SCHEMA):
        raise ValueError('invalid_emission_evidence_schema')
    if total <= 0 or miner <= 0:
        raise ValueError('no_positive_chain_miner_pool')
    return total, miner


def validate_evidence(artifact):
    if artifact.get('network') != 'finney' or artifact.get('minerSharePolicy') != CHAIN_SHARE_POLICY:
        raise ValueError('invalid_chain_emission_policy_domain')
    total, miner = summarize(artifact.get('emissionEvidence'), artifact['blocksPerEpoch'])
    if (Fraction(artifact['emissionsAlpha']) != Fraction(total, 10**9)
            or Fraction(artifact['minerShare']) != Fraction(miner, total)):
        raise ValueError('chain_miner_pool_does_not_match_evidence')
    return Fraction(miner, total)


def chain_sample(rate, weights, gamma):
    if (not isinstance(weights, list) or len(weights) != 5
            or any(type(v) is not int or not 0 <= v <= WEIGHT_ONE for v in weights)):
        raise ValueError('chain_emission_vector_unavailable')
    if not isinstance(gamma, list) or any(
            not isinstance(pair, (list, tuple)) or len(pair) != 2
            or type(pair[1]) is not int for pair in gamma):
        raise ValueError('invalid_chain_gamma_emission')
    sample = [rate, list(map(str, weights))]
    if gamma:
        sample.append([[target, str(share)] for target, share in gamma])
    return sample


def evidence_for(samples, period):
    # Keep historical no-Gamma artifacts byte-for-byte identical.
    schema = GAMMA_SCHEMA if any(len(s) == 3 for s in samples) else EVIDENCE_SCHEMA
    evidence = {'schema': schema, 'samples': samples}
    summarize(evidence, period)
    return evidence


def expand_history(start, end, history):
    """Expand validated changed-state records, applying the parent vector first."""
    if start - 1 not in history or set(history[start - 1]) not in ({'rate', 'weights'}, {'rate', 'weights', 'gamma'}):
        raise ValueError('missing_initial_emission_history')
    state = dict(history[start - 1])
    samples = []
    for block in range(start, end):
        # Both allocations come from b-1, even when they change together.
        parent_weights, parent_gamma = state['weights'], state.get('gamma', [])
        state.update(history.get(block, {}))
        weights = state['weights']
        if not isinstance(weights, list) or any(type(v) is not int for v in weights):
            raise ValueError('chain_emission_vector_unavailable')
        samples.append(chain_sample(state['rate'], parent_weights, parent_gamma))
    return evidence_for(samples, end - start)


async def collect_points(client, keys, start, end, first_hash):
    """Bounded safe-RPC path only for an explicitly disabled range RPC."""
    raw = client._substrate.raw
    gate = asyncio.Semaphore(4)

    async def point(block, block_hash=None):
        async with gate:
            block_hash = block_hash or await client._substrate.block_hash(block)
            result = await raw.rpc_request('state_queryStorageAt', [list(keys), block_hash])
        if (not isinstance(result, list) or len(result) != 1 or not isinstance(result[0], dict)
                or set(result[0]) != {'block', 'changes'} or result[0]['block'] != block_hash
                or not isinstance(result[0]['changes'], list) or len(result[0]['changes']) != len(keys)):
            raise ValueError('incomplete_emission_point_history')
        return block, result[0]

    # Check the oldest required state first. A pruned/unavailable archive must
    # fail before any fan-out, not consume hundreds of failed requests.
    initial = await point(start - 1, first_hash)
    tasks = [asyncio.create_task(point(block)) for block in range(start, end)]
    try:
        points = [initial, *await asyncio.gather(*tasks)]
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    known = {group['block']: block for block, group in points}
    if len(known) != end - start + 1:
        raise ValueError('noncanonical_emission_point_history')
    return [group for _, group in points], known


async def collect_history(client, netuid, start, end):
    """Pinned SDK metadata + one bounded standard Substrate storage-history RPC.

    No raw keys or decoders are hardcoded. A range crossing a runtime-codec
    change is deferred. An explicitly unsupported/unsafe-disabled range RPC
    negotiates the bounded safe point-batch API, never on transport/rate errors.
    """
    from bittensor._transport.storage import decode_storage_value
    raw = client._substrate.raw
    first_hash, last_hash = await asyncio.gather(
        client._substrate.block_hash(start - 1), client._substrate.block_hash(end - 1))
    first_codec, codec = await asyncio.gather(
        raw._runtimes.codec_at(first_hash), raw._runtimes.codec_at(last_hash))
    if first_codec is not codec:
        raise ValueError('emission_window_spans_runtime_upgrade')
    names = ('SubnetAlphaOutEmission', 'SubnetEmissionWeights')
    entries = {name: codec.storage_entry('SubtensorModule', name) for name in names}
    from bittensor._transport.errors import StorageFunctionNotFound
    try:
        entries[GAMMA_STORAGE] = codec.storage_entry('SubtensorModule', GAMMA_STORAGE)
    except StorageFunctionNotFound:
        pass  # Older runtime metadata only exposes the five base shares.
    keys = {'0x' + codec.storage_key(entry, [netuid]).hex(): name for name, entry in entries.items()}
    if len(keys) != len(entries):
        raise ValueError('invalid_emission_storage_metadata')
    from bittensor._transport.errors import SubstrateRequestException
    known = {first_hash: start - 1, last_hash: end - 1}
    try:
        groups = await raw.rpc_request('state_queryStorage', [list(keys), first_hash, last_hash])
    except SubstrateRequestException as exc:
        payload = exc.payload or {}
        error = payload.get('error', payload)
        if not isinstance(error, dict):
            raise
        unsupported = (error.get('code') == -32601 or
                       (error.get('code') == 4003 and
                        error.get('message') == 'RPC call is unsafe to be called externally'))
        limits = error.get('data', {})
        maximum = limits.get('max_blocks') if isinstance(limits, dict) else None
        range_limited = (error.get('code') == -32602 and type(maximum) is int
                         and 2 <= maximum < end - start + 1
                         and limits.get('max_step') == maximum - 1
                         and limits.get('requested_blocks') == end - start + 1)
        if unsupported:
            groups, known = await collect_points(client, keys, start, end, first_hash)
        elif range_limited:
            # Every page includes its initial storage state. Disjoint page
            # boundaries preserve changes and the parent-vector convention.
            # Only a structured range-limit response permits this retry;
            # transport errors, pruned state and rate limits still fail closed.
            groups = []
            for lower in range(start - 1, end, maximum):
                upper = min(end - 1, lower + maximum - 1)
                lower_hash = first_hash if lower == start - 1 else await client._substrate.block_hash(lower)
                upper_hash = last_hash if upper == end - 1 else await client._substrate.block_hash(upper)
                page = await raw.rpc_request('state_queryStorage', [list(keys), lower_hash, upper_hash])
                if not isinstance(page, list) or not 1 <= len(page) <= upper - lower + 1:
                    raise ValueError('invalid_emission_storage_history_page')
                known.update({lower_hash: lower, upper_hash: upper})
                groups.extend(page)
        else:
            raise
    if not isinstance(groups, list) or not 1 <= len(groups) <= end - start + 1:
        raise ValueError('invalid_emission_storage_history')
    history, previous = {}, start - 2
    for group in groups:
        if (not isinstance(group, dict) or set(group) != {'block', 'changes'}
                or not isinstance(group['changes'], list) or not 1 <= len(group['changes']) <= len(keys)):
            raise ValueError('invalid_emission_storage_history')
        block_hash = group['block']
        if block_hash in known:
            block = known[block_hash]
        else:
            header = await raw.rpc_request('chain_getHeader', [block_hash])
            if not isinstance(header, dict) or not isinstance(header.get('number'), str):
                raise ValueError('invalid_emission_history_header')
            block = int(header['number'], 16)
            if await client._substrate.block_hash(block) != block_hash:
                raise ValueError('noncanonical_emission_history_block')
        if not previous < block < end or block < start - 1:
            raise ValueError('unordered_emission_storage_history')
        previous = block
        changes = {}
        for change in group['changes']:
            if not isinstance(change, list) or len(change) != 2:
                raise ValueError('invalid_emission_storage_change')
            key, value = change
            if not isinstance(key, str) or key not in keys:
                raise ValueError('invalid_emission_storage_change')
            name = keys[key]
            field = {names[0]: 'rate', names[1]: 'weights', GAMMA_STORAGE: 'gamma'}[name]
            if field in changes:
                raise ValueError('duplicate_emission_storage_change')
            if field == 'gamma' and value is None:
                # ValueQuery defaults to an empty list for unset storage.
                changes[field] = []
            elif not isinstance(value, str) or not re.fullmatch(r'0x(?:[a-fA-F0-9]{2})*', value):
                raise ValueError('invalid_emission_storage_change')
            else:
                changes[field] = decode_storage_value(codec, entries[name], bytes.fromhex(value[2:]))
        if block == start - 1:
            if len(changes) != len(entries):
                raise ValueError('missing_initial_emission_history')
            changes.setdefault('gamma', [])
        history[block] = changes
    return expand_history(start, end, history)


async def collect_evidence(client, netuid, start, end):
    if (type(start) is not int or type(end) is not int or start < 1
            or not 2 <= end - start <= MAX_SAMPLES):
        raise ValueError('invalid_emission_evidence_window')
    raw = getattr(getattr(client, '_substrate', None), 'raw', None)
    if raw is not None and hasattr(raw, '_runtimes') and callable(getattr(raw, 'rpc_request', None)):
        from bittensor._transport.errors import SubstrateRequestException
        from bittensor.result import ChainError
        try:
            return await collect_history(client, netuid, start, end)
        except (SubstrateRequestException, ChainError):
            raise ValueError('chain_emission_history_unavailable') from None
    gate = asyncio.Semaphore(8)

    async def sample(block):
        async with gate:
            rate, raw = await asyncio.gather(
                client.query(('SubtensorModule', 'SubnetAlphaOutEmission'), [netuid], block=block),
                client.query(('SubtensorModule', 'SubnetEmissionWeights'), [netuid], block=block - 1))
        if (not isinstance(raw, list) or len(raw) != 5
                or any(type(v) is not int or not 0 <= v <= WEIGHT_ONE for v in raw)):
            raise ValueError('chain_emission_vector_unavailable')
        gamma = []
        if sum(raw) < WEIGHT_ONE:
            async with gate:
                gamma = await client.query(('SubtensorModule', GAMMA_STORAGE), [netuid], block=block - 1)
        return chain_sample(rate, raw, gamma)

    tasks = [asyncio.create_task(sample(block)) for block in range(start, end)]
    try:
        samples = await asyncio.gather(*tasks)
    finally:
        # A single failed/archive read or cancellation must not leave RPC work
        # running behind a closed client or mark partially checked data trusted.
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return evidence_for(samples, end - start)


async def verify_chain_evidence(client, artifact):
    if artifact.get('minerSharePolicy') != CHAIN_SHARE_POLICY:
        return
    validate_evidence(artifact)
    expected = await collect_evidence(client, artifact['netuid'], artifact['startBlock'], artifact['endBlock'])
    if expected != artifact['emissionEvidence']:
        raise ValueError('chain_emission_evidence_mismatch')
