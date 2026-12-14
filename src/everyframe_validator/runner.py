"""External validator loop. Fetch → authenticate → score → optional local signing."""

import asyncio
from contextlib import redirect_stdout
import io
import json
import signal
import time
from types import SimpleNamespace

from .core import validator, reconcile_weights
from .core.chain_scope import scope, read_network, rpc_options
from .core.reward_policy import seal_epoch, digest
from .feed import fetch, verify, FeedUnavailable
from .state import locked, load_config, journal_rows, atomic_json, signing_grant, recheck_signing
from .diagnostics import diagnostic
from .wallet import checked_wallet


async def chain_target(config):
    import bittensor as bt

    domain = scope(config["network"], config["netuid"])
    async with bt.Client(
        network=read_network(domain),
        **rpc_options(domain),
        fallback_endpoints=[],
        archive_endpoints=[],
        retry_forever=False,
    ) as client:
        if await client._substrate.block_hash(0) != domain["genesis"]:
            raise ValueError("wrong_chain")
        head_hash = await client._substrate.raw.get_chain_finalised_head()
        head = await client._substrate.raw.get_block_number(head_hash)
        params = await client.subnets.subnet_hyperparameters(
            domain["netuid"], block=head
        )
        period = params["tempo"] + 1
        if not 2 <= period <= 1000 or config["versionKey"] < params["weights_version"]:
            raise ValueError("unsupported_chain_policy")
        return head // period - 1, head // period


async def captured(call, args):
    output = io.StringIO()
    with redirect_stdout(output):
        await call(args)
    return [
        json.loads(line)
        for line in output.getvalue().splitlines()
        if line.startswith("{")
    ]


async def reconcile(root, config):
    args = SimpleNamespace(
        network=config["network"],
        netuid=config["netuid"],
        journal=str(root / "journal.db"),
        validator_hotkey=config["validatorHotkey"],
    )
    return await captured(reconcile_weights.main, args)


async def tick(root, submit=False, only_reconcile=False, weight_interval_blocks=0, missing_accounting='wait',
               weight_cadence='block', accounting_grace_blocks=25, require_authorization=False):
    with locked(root) as root:
        try:
            if only_reconcile and any(r['record'].get('cadence') in ('chain-epoch-v2', 'chain-epoch-v3') for r in journal_rows(root)):
                from .scheduled import reconcile_only
                result = await reconcile_only(root, load_config(root))
            elif weight_cadence == 'chain' and not only_reconcile:
                from .scheduled import tick as scheduled_tick
                result = await scheduled_tick(root, load_config(root), submit,
                                              weight_interval_blocks or 100, missing_accounting,
                                              accounting_grace_blocks, require_authorization=require_authorization)
            elif weight_interval_blocks and not only_reconcile:
                from .cadence import tick as cadence_tick
                result = await cadence_tick(root, load_config(root), submit, weight_interval_blocks, missing_accounting,
                                            weight_cadence, accounting_grace_blocks,
                                            require_authorization=require_authorization)
            else:
                result = await _tick(root, submit, only_reconcile, require_authorization)
        except asyncio.CancelledError:
            atomic_json(
                root / "status.json",
                {**diagnostic(TimeoutError()), "atMs": int(time.time() * 1000)},
            )
            raise
        except Exception as exc:
            atomic_json(
                root / "status.json",
                {**diagnostic(exc), "atMs": int(time.time() * 1000)},
            )
            raise
        atomic_json(root / "status.json", {**result, "atMs": int(time.time() * 1000)})
        return result


async def _tick(root, submit=False, only_reconcile=False, require_authorization=False):
    c = load_config(root)
    domain = scope(c["network"], c["netuid"])
    rows = journal_rows(root)
    reports = []
    if any(
        r["state"] in ("pending_reveal", "finalized", "unknown", "submitting")
        for r in rows
    ):
        reports = await reconcile(root, c)
        rows = journal_rows(root)
    unresolved = [r for r in rows if r["state"] in ("submitting", "unknown")]
    if unresolved:
        return {
            "state": "blocked",
            "reason": "uncertain_submission",
            "reports": reports,
            "submittedTransaction": False,
            "runs": [{"id": r["id"], "state": r["state"]} for r in unresolved],
            "next": "Run reconcile to check finalized evidence. Never clear the journal or repeat an uncertain transaction.",
        }
    pending = [r for r in rows if r["state"] in ("pending_reveal", "finalized", "commit_finalized")]
    if pending:
        return {
            "state": "pending_reveal"
            if any(r["state"] in ("pending_reveal", "commit_finalized") for r in pending)
            else "awaiting_readback",
            "reason": "waiting_for_finalized_chain_evidence",
            "reports": reports,
            "submittedTransaction": False,
            "next": "Keep the validator running. No new submission is needed while waiting.",
        }
    if only_reconcile:
        return {
            "state": "reconciled" if reports else "nothing_to_reconcile",
            "reports": reports,
            "submittedTransaction": False,
        }
    if submit:
        checked_wallet(c)
    epoch, open_epoch = await chain_target(c)
    if epoch < 0:
        return {"state": "waiting", "reason": "no_closed_epoch"}
    if any(
        r["state"] != "not_submitted"
        and (r["record"]["epoch"] >= epoch or r["record"]["openEpoch"] >= open_epoch)
        for r in rows
    ):
        return {"state": "already_submitted", "epoch": epoch}
    grant = signing_grant(root, c, require_authorization) if submit else None
    try:
        raw = await asyncio.to_thread(fetch, c["feed"], epoch)
    except FeedUnavailable:
        return {
            "state": "waiting",
            "reason": "newest_epoch_not_published",
            "epoch": epoch,
        }
    payload = verify(raw, c["publicKey"], domain, epoch)
    # Store the WHOLE signed payload hash immutably, including identity bindings.
    # The artifact DB hash alone would not detect a conflicting hotkey map.
    cache = root / "accepted"
    cache.mkdir(mode=0o700, exist_ok=True)
    atomic_json(
        cache / (str(epoch) + ".json"), {"payloadHash": digest(payload)}, immutable=True
    )
    seal_epoch(root / "epochs.db", payload["artifact"])
    atomic_json(root / "bindings.json", payload["bindings"])
    args = SimpleNamespace(
        network=c["network"],
        netuid=c["netuid"],
        submit=submit,
        signing_grant=grant,
        recheck_signing=lambda: recheck_signing(root, c, grant),
        epochs=str(root / "epochs.db"),
        bindings=str(root / "bindings.json"),
        validator_hotkey=c["validatorHotkey"],
        version_key=c["versionKey"],
        wallet=c.get("wallet"),
        wallet_hotkey=c.get("walletHotkey", "default"),
        wallet_path=c.get("walletPath"),
        wallet_password_file=c.get("walletPasswordFile"),
        journal=str(root / "journal.db"),
        test_job_id=[],
    )
    records = await captured(validator.main, args)
    record = next((r for r in records if "plan" in r), None)
    if record is None:
        raise ValueError("missing_weight_plan")
    result = {
        "state": "dry_run",
        "epoch": epoch,
        "netuid": c["netuid"],
        "payloadHash": digest(payload),
        "weights": record["plan"]["quantized"],
        "allBurn": record["plan"]["allBurn"],
        "submittedTransaction": False,
    }
    if submit:
        outcome = records[-1]
        result.update(
            state=outcome.get("state", "unknown"),
            submittedTransaction=outcome.get("state")
            in ("pending_reveal", "finalized"),
        )
        if outcome.get("reason"):
            result["reason"] = outcome["reason"]
    return result


async def run(root, submit=False, once=False, interval=60, weight_interval_blocks=0, missing_accounting='wait',
              weight_cadence='block', accounting_grace_blocks=25, require_authorization=False):
    # Docker sends SIGTERM to PID 1. Finish the current bounded accounting /
    # submission iteration, then exit without starting another or sleeping.
    # Cancelling a broadcast mid-flight would instead require reconciliation.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    previous = signal.getsignal(signal.SIGTERM)
    installed = False
    last_consent_error = None
    remind_at = 0
    try:
        try:
            loop.add_signal_handler(signal.SIGTERM, stop.set)
            installed = True
        except (NotImplementedError, RuntimeError, ValueError):
            pass
        while not stop.is_set():
            try:
                result = await asyncio.wait_for(tick(root, submit=submit, weight_interval_blocks=weight_interval_blocks,
                                                    missing_accounting=missing_accounting, weight_cadence=weight_cadence,
                                                    accounting_grace_blocks=accounting_grace_blocks,
                                                    require_authorization=require_authorization), timeout=300)
                failed = result["state"] == "blocked"
            except Exception as exc:
                failed = True
                result = diagnostic(exc)
            # Keep checking for an operator renewal and writing status.json on
            # every tick. Limit only identical, persistent consent log entries.
            code = result.get("code")
            if code in {"authorization_expired", "authorization_exhausted", "authorization_invalid",
                        "authorization_missing"}:
                if code != last_consent_error or loop.time() >= remind_at:
                    print(json.dumps(result), flush=True)
                    last_consent_error = code
                    remind_at = loop.time() + 3600
            else:
                last_consent_error = None
                print(json.dumps(result), flush=True)
            if once:
                return 2 if failed else 0
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
        return 0
    finally:
        if installed:
            loop.remove_signal_handler(signal.SIGTERM)
            signal.signal(signal.SIGTERM, previous)
