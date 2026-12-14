"""Operator CLI; keys stay local, only run --submit enables signing."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import time
import uuid

from . import __version__
from .core.chain_scope import DAY_MS, MAX_AUTHORIZATION_YEARS, anniversary_ms, scope
from .feed import PROFILES, public_key, validate_url
from .state import initialize, locked, load_config, atomic_json, status_snapshot
from .runner import run, tick
from .diagnostics import diagnostic
from .doctor import doctor
from .core.rpc import validate_endpoint
from .wallet import checked_wallet

DEFAULT_AUTHORIZATION_YEARS = 10


def parser():
    p = argparse.ArgumentParser(description="EveryFrame independent validator. Mainnet SN117; dry-run by default.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="Initialize private profile (no network calls or transactions)")
    init.add_argument("--network", choices=PROFILES, default="mainnet")
    init.add_argument("--validator-hotkey", required=True, help="Public SS58 hotkey, never a seed")
    init.add_argument("--wallet", help="Local Bittensor wallet name (needed only for submission)")
    init.add_argument("--wallet-hotkey", default="default")
    init.add_argument("--wallet-path", help="Absolute parent containing wallet directories, e.g. /root/.bittensor/wallets (not /root/.bittensor/wallets/default); mounted read-only in Docker")
    init.add_argument("--wallet-password-file", help="Owner-only JSON with hotkey password, not the seed")
    init.add_argument("--feed-url", help="Explicit trusted HTTPS feed override")
    init.add_argument("--public-key", help="Pinned Ed25519 DER/base64 accounting signer override")
    init.add_argument("--version-key", type=int)
    commands = {"init": init}
    for name, help_text in (("run", "Validate continuously; never signs without --submit"),
                            ("status", "Inspect local profile and submission states"),
                            ("doctor", "Check profile, journal, wallet identity, chain and feed without signing"),
                            ("reconcile", "Read chain evidence for submitted weights; never resubmit"),
                            ("authorize", "Set optional limits for run --submit --require-authorization")):
        commands[name] = sub.add_parser(name, help=help_text, allow_abbrev=False)
    for item in commands.values():
        item.add_argument("--state-dir", required=True, help="Dedicated private directory for this network and hotkey")
    pool = sub.add_parser('accept-treasury-wallet', aliases=['accept-contest-pool'],
                          help='Optional treasury identity override; the official mainnet treasury is already bundled')
    pool.add_argument('--state-dir', required=True)
    pool.add_argument('--hotkey', help='Legacy fixed-recipient mode; omit to rotate across the coldkey\'s registered UIDs')
    pool.add_argument('--coldkey', required=True)
    pool.add_argument('--yes', action='store_true', help='Accept that unused miner allocation funds the treasury wallet')
    commands["run"].add_argument("--submit", action="store_true",
                                 help="Sign and send weights with the configured hotkey. No time or count limit by default.")
    for name in ("run", "doctor"):
        commands[name].add_argument("--require-authorization", action="store_true",
                                    help="Enforce the optional local grant and its expiry and submission limits")
    commands["run"].add_argument("--once", action="store_true")
    for name in ('run', 'doctor', 'reconcile'):
        commands[name].add_argument('--rpc-url', help='Override Finney/test RPC with wss:// URL; or set EVERYFRAME_RPC_URL. No credentials in URLs.')
    commands["run"].add_argument("--interval", type=int, default=60, help="Seconds between status/check iterations (default 60)")
    commands["run"].add_argument("--weight-cadence", choices=("chain", "epoch", "block"), default="chain",
                                help="One allocation per actual chain epoch. Old epoch/block values are compatibility aliases for chain.")
    commands["run"].add_argument("--accounting-grace-blocks", type=int, default=25,
                                help="Legacy compatibility option; canonical assignments never infer burn from a missing feed")
    commands["run"].add_argument("--weight-interval-blocks", type=int, default=100,
                                help="Minimum blocks between finalized submissions (default 100); 0 retains legacy epoch/reveal gating")
    commands["run"].add_argument("--missing-accounting", choices=("wait", "burn"), default="burn",
                                help="Legacy compatibility option; canonical mode always waits on HTTP 404. Burns require authenticated zero-work or a signed reuse-burn assignment.")
    commands["doctor"].add_argument("--offline", action="store_true", help="Skip RPC and feed checks")
    commands['doctor'].add_argument('--check-emissions', action='store_true',
                                   help='Read-only archive/RPC readiness probe for chain-miner-emission-v1 before coordinated activation')
    term = commands["authorize"].add_mutually_exclusive_group()
    term.add_argument("--days", type=int, help="Choose a short term of 1 to 365 days")
    term.add_argument("--years", type=int, choices=range(1, MAX_AUTHORIZATION_YEARS + 1),
                      help=f"UTC calendar years (default {DEFAULT_AUTHORIZATION_YEARS})")
    commands["authorize"].add_argument("--max-submissions", type=int,
                                       help="Total cap (default 100,000, or 10,000 per year with --years, or 1,000 with --days)")
    commands["authorize"].add_argument("--yes", action="store_true", help="Acknowledge future run --submit can sign transactions and incur fees")
    return p


def main():
    os.umask(0o077)
    p = parser()
    args = p.parse_args()
    root = Path(args.state_dir).absolute()
    try:
        if getattr(args, 'rpc_url', None):
            os.environ['EVERYFRAME_RPC_URL'] = validate_endpoint(args.rpc_url)
        if args.command == "init":
            from bittensor.wallets import is_bittensor_address
            if not is_bittensor_address(args.validator_hotkey):
                raise ValueError("invalid_public_hotkey")
            profile = PROFILES[args.network]
            config = {**profile, "validatorHotkey": args.validator_hotkey, "wallet": args.wallet,
                      "walletHotkey": args.wallet_hotkey, "walletPath": args.wallet_path,
                      "walletPasswordFile": args.wallet_password_file}
            if args.feed_url:
                config["feed"] = args.feed_url
            if args.public_key:
                config["publicKey"] = args.public_key
            if args.version_key is not None:
                if args.version_key < profile["versionKey"]:
                    raise ValueError("outdated_version_key")
                config["versionKey"] = args.version_key
            validate_url(config["feed"])
            public_key(config["publicKey"])
            if args.wallet:
                checked_wallet(config)
            elif args.wallet_path is not None or args.wallet_password_file is not None:
                raise ValueError("wallet_not_configured")
            initialize(root, config)
            result = {"state": "initialized", "netuid": config["netuid"], "signingEnabled": False,
                      "message": "Profile ready. Feed availability and validator permit are checked during run."}
        elif args.command in ('accept-treasury-wallet', 'accept-contest-pool'):
            if not args.yes:
                p.error('accept-treasury-wallet requires --yes after reviewing the published treasury wallet coldkey')
            from .core import contest_pool, prize_pool
            with locked(root) as directory:
                load_config(directory)
                result = (contest_pool.accept(directory, {'hotkey':args.hotkey, 'coldkey':args.coldkey}) if args.hotkey
                          else prize_pool.accept(directory, {'coldkey':args.coldkey}))
                result['message'] = 'Treasury wallet accepted. Signing authorization is unchanged.'
        elif args.command == "authorize":
            years = DEFAULT_AUTHORIZATION_YEARS if args.years is None else args.years
            limit = args.max_submissions
            if limit is None:
                limit = years * 10_000 if args.days is None else 1000
            if not args.yes or (args.days is not None and not 1 <= args.days <= 365) or not 1 <= limit <= 1000000:
                p.error("authorize requires --yes, a valid term and --max-submissions 1..1000000")
            with locked(root) as directory:
                c = load_config(directory)
                checked_wallet(c)
                now = int(time.time() * 1000)
                expires = (anniversary_ms(now, years) if args.days is None
                           else now + args.days * DAY_MS)
                consent = {**scope(c["network"], c["netuid"]), "action": "submit-reward-weights",
                           "validatorHotkey": c["validatorHotkey"], "versionKey": c["versionKey"],
                           "issuedAt": now, "expiresAt": expires,
                           "maxSubmissions": limit, "id": str(uuid.uuid4())}
                atomic_json(directory / "authorization.json", consent)
            result = {"state": "authorized_locally", "expiresAt": consent["expiresAt"],
                      "maxSubmissions": limit, "submittedTransaction": False,
                      "message": "This grant limits signing only with run --submit --require-authorization."}
        elif args.command == "status":
            result = status_snapshot(root)
        elif args.command == "doctor":
            if args.offline and args.check_emissions:
                p.error('--check-emissions requires network access; do not combine it with --offline')
            result = asyncio.run(asyncio.wait_for(doctor(
                root, offline=args.offline, check_emissions=args.check_emissions,
                require_authorization=args.require_authorization), timeout=180))
        elif args.command == "reconcile":
            result = asyncio.run(asyncio.wait_for(tick(root, only_reconcile=True), timeout=300))
        else:
            if args.require_authorization and not args.submit:
                p.error("--require-authorization needs --submit when running the validator")
            if not 15 <= args.interval <= 3600:
                p.error("interval must be 15..3600 seconds")
            if args.weight_interval_blocks != 0 and not 100 <= args.weight_interval_blocks <= 10000:
                p.error("weight-interval-blocks must be 0 or 100..10000")
            if not 0 <= args.accounting_grace_blocks <= 1000:
                p.error("accounting-grace-blocks must be 0..1000")
            if args.missing_accounting == 'burn' and not args.weight_interval_blocks:
                p.error("legacy cadence requires --missing-accounting wait")
            raise SystemExit(asyncio.run(run(root, submit=args.submit, once=args.once, interval=args.interval,
                                            require_authorization=args.require_authorization,
                                            weight_interval_blocks=args.weight_interval_blocks,
                                            missing_accounting=args.missing_accounting, weight_cadence='chain',
                                            accounting_grace_blocks=args.accounting_grace_blocks)))
        print(json.dumps(result))
        if args.command == "doctor" and not result["ok"]:
            raise SystemExit(2)
        if args.command == "reconcile" and result["state"] == "blocked":
            raise SystemExit(2)
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:
        print(json.dumps(diagnostic(exc)))
        raise SystemExit(2)
