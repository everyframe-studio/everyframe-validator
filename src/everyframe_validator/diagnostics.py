"""Allowlisted operator diagnostics; never expose raw provider/SDK exceptions."""

import json
import ssl
import sqlite3
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from bittensor.result import ChainError, PolicyError
from .wallet import WalletConfigurationError


ERRORS = {
    'no_registered_prize_pool_uids': ('no_registered_prize_pool_uids', 'No registered UID belongs to the configured treasury wallet coldkey at the finalized snapshot. No substitute recipient was used.'),
    'prize_pool_wrong_snapshot_or_seed': ('invalid_prize_pool_selection', 'The treasury wallet selection is not bound to the finalized report and epoch. No weights were submitted.'),
    'prize_pool_owner_mapping_inconsistent': ('invalid_prize_pool_ownership', 'Treasury wallet hotkey ownership and the finalized metagraph disagree. No alternate UID was selected.'),
    'contest_pool_acceptance_required': ('contest_pool_acceptance_required', 'This assignment uses a custom treasury or chain domain outside the bundled mainnet default. Verify the recipient before using an explicit override. Ordinary mainnet updates need no treasury acceptance command.'),
    'contest_pool_consent_mismatch': ('contest_pool_consent_mismatch', 'The signed treasury wallet recipient differs from your accepted identity. Preserve state and verify the published addresses.'),
    'contest_pool_identity_changed': ('contest_pool_identity_changed', 'The treasury wallet recipient UID or ownership changed. Submission is stopped; preserve state and check the finalized registration.'),
    'contest_pool_policy_downgrade': ('contest_pool_policy_downgrade', 'An older allocation policy appeared after treasury wallet funding was activated. Preserve the journal and check the publisher.'),
    'contest_pool_not_registered': ('contest_pool_not_registered', 'The treasury wallet hotkey is not registered under the specified coldkey. No allocation was sent.'),
    'contest_pool_activation_must_be_future': ('contest_pool_activation_must_be_future', 'Choose a future chain epoch after participating validators upgrade and accept the recipient.'),
    'contest_pool_activation_conflict': ('contest_pool_activation_conflict', 'The requested treasury wallet configuration differs from its durable marker. Preserve the marker and coordinate a migration.'),
    'contest_pool_must_not_belong_to_owner': ('contest_pool_must_not_belong_to_owner', 'Use the registered treasury wallet miner under a separate non-owner coldkey.'),
    'contest_pool_does_not_match_chain': ('contest_pool_does_not_match_chain', 'The signed treasury wallet identity does not match the finalized chain snapshot. No weights were submitted.'),
    'invalid_burn_owner_snapshot': ('invalid_burn_snapshot', 'The RPC returned invalid owner or metagraph evidence for the pinned block. No alternate target was chosen.'),
    'invalid_burn_selection_seed': ('invalid_burn_selection', 'The deterministic burn seed or candidate count is invalid. No weights were submitted.'),
    'invalid_burn_rotation_activation_epoch': ('invalid_burn_activation', 'Use a nonnegative chain epoch for the coordinated burn-policy activation.'),
    'assignment_publisher_busy': ('assignment_publisher_busy', 'Another assignment publisher is active for this output. Retry after it exits; do not delete its lock or change state.'),
    'invalid_assignment_publisher_lock': ('invalid_publisher_lock', 'The assignment publication lock must be an operator-owned regular file with mode 0600.'),
    'invalid_burn_selection': ('invalid_burn_selection', 'The signed burn selection is malformed. Preserve state and check the assignment publisher; no alternate target was chosen.'),
    'burn_selection_wrong_snapshot': ('invalid_burn_snapshot', 'The burn selection does not match its finalized epoch-start block. No alternate target was chosen.'),
    'burn_selection_wrong_seed': ('invalid_burn_selection', 'The deterministic burn seed does not match the assignment. No weights were submitted.'),
    'burn_selection_does_not_match_chain': ('invalid_burn_selection', 'The burn target differs from the independently reconstructed owner-UID selection. No weights were submitted.'),
    'burn_owner_mapping_inconsistent': ('invalid_burn_ownership', 'The finalized owner hotkey list and metagraph disagree. Wait for verified chain evidence.'),
    'no_registered_owner_burn_candidates': ('no_owner_burn_candidates', 'No eligible registered owner hotkey exists at the pinned block. No substitute or fabricated work was used.'),
    'burn_selection_ownership_changed': ('burn_ownership_changed', 'The selected UID, hotkey or owner changed. Wait for a new verified assignment; this epoch is not rerolled.'),
    'immutable_burn_selection_conflict': ('conflicting_burn_selection', 'This epoch conflicts with a previously verified burn selection. Preserve the journal and investigate.'),
    'invalid_burn_policy_pin': ('invalid_burn_policy_pin', 'The durable burn-policy marker is invalid. Preserve state and investigate rather than clearing it.'),
    'burn_policy_downgrade': ('burn_policy_downgrade', 'A legacy assignment appeared after deterministic burn selection was activated. Wait for the correct publisher; preserve state.'),
    'burn_activation_conflict': ('burn_activation_conflict', 'The requested activation epoch conflicts with the durable publisher setting. Do not rewrite prior assignments.'),
    'chain_emission_history_unavailable': ('emission_history_unavailable', 'The RPC could not supply finalized emission history. Use a genesis-checked archive RPC supporting state_queryStorage or historical state_queryStorageAt; no assumed percentage or weights were submitted.'),
    'chain_emission_evidence_mismatch': ('emission_evidence_mismatch', 'The signed emission samples do not match finalized chain storage. Preserve state and investigate the publisher; no weights were submitted.'),
    'chain_miner_pool_does_not_match_evidence': ('invalid_miner_pool', 'The reported miner pool does not match its per-block emission evidence. No weights were submitted.'),
    'immutable_emission_evidence_conflict': ('conflicting_emission_evidence', 'Emission evidence conflicts with an already verified immutable artifact. Preserve state and investigate; do not clear the cache or journal.'),
    'emission_window_spans_runtime_upgrade': ('emission_runtime_transition', 'The accounting window spans different runtime codecs. Defer the window rather than guessing emission metadata; no weights were submitted.'),
    'invalid_assignment_chain_schedule': ('invalid_assignment_schedule', 'The canonical assignment could not be bound to finalized epoch-start blocks. No weights were submitted.'),
    'assignment_does_not_match_finalized_chain_epoch': ('invalid_assignment_schedule', 'The signed assignment does not match this finalized chain epoch. Preserve state and check the publisher; no alternate report was selected.'),
    'assigned_accounting_provenance_mismatch': ('assigned_accounting_mismatch', 'The accounting hash or chain provenance does not match the signed assignment. No weights were submitted.'),
    "invalid_wallet_path": ("invalid_wallet_path", "Use an absolute parent directory containing wallet names for --wallet-path, not the named wallet directory."),
    "invalid_wallet_configuration": ("invalid_wallet_configuration", "Check the wallet and hotkey names. --wallet-path must be their parent directory."),
    "wallet_path_includes_name": ("wallet_path_includes_name", "walletPath already includes the wallet name, which the SDK appends again. Correct only walletPath to the suggested parent, then rerun doctor. No profile or wallet was changed."),
    "wallet_hotkey_missing": ("wallet_hotkey_missing", "The configured private hotkey file is missing or not a regular file. Check the resolved hotkeyFile and wallet parent directory; restore the intended wallet, never create a replacement identity."),
    "wallet_file_unreadable": ("wallet_file_unreadable", "The operator cannot access a configured wallet file. Check the resolved paths, permissions and read-only wallet mounts."),
    "wallet_public_metadata_invalid": ("wallet_public_metadata_invalid", "The configured hotkey has missing, conflicting or invalid public metadata. A separate hotkeypub.txt is not required when public metadata is present in the hotkey. Check the intended existing wallet; do not regenerate keys or reset validator state."),
    'chain_epoch_schedule_unavailable': ('chain_schedule_unavailable', 'Cannot verify the finalized subnet epoch schedule. Check RPC/runtime compatibility; no weights were submitted.'),
    'timelock_schedule_unavailable': ('timelock_schedule_unavailable', 'The SDK did not supply a verifiable future reveal schedule. No transaction was broadcast.'),
    'timelock_schedule_not_future': ('timelock_schedule_not_future', 'The planned reveal time is already past. Check the chain and SDK schedule; no transaction was broadcast.'),
    'timelock_reveal_window_collision': ('reveal_window_collision', 'The planned reveal overlaps an existing allocation window. Waiting for a distinct chain epoch; no transaction was broadcast.'),
    'chain_changed_before_broadcast': ('chain_changed_before_broadcast', 'The chain epoch, identity or pending commitments changed during preparation. No transaction was broadcast; the next check will re-evaluate.'),
    'invalid_reward_schedule_cursor': ('invalid_reward_schedule_cursor', 'The durable accounting cursor is invalid. Preserve the journal and investigate; do not reset state to replay rewards.'),
    "invalid_rpc_endpoint": ("invalid_rpc_endpoint", "Use a wss:// RPC URL without credentials, query or fragment; local ws:// loopback is also supported. Use header-auth environment variables for API keys."),
    "conflicting_rpc_credentials": ("invalid_rpc_credentials", "Set only one of EVERYFRAME_RPC_API_KEY or EVERYFRAME_RPC_API_KEY_FILE."),
    "invalid_rpc_credentials": ("invalid_rpc_credentials", "RPC authentication requires one nonempty key without whitespace, up to 4096 characters."),
    "rpc_auth_requires_explicit_wss_endpoint": ("invalid_rpc_endpoint", "Set EVERYFRAME_RPC_URL to the intended wss:// provider endpoint before enabling API-key authentication."),
    "state_directory_must_be_owned_and_mode_700": (
        "unsafe_state_permissions",
        "Use an operator-owned state directory with mode 0700.",
    ),
    "private_file_permissions": (
        "unsafe_state_permissions",
        "Private profile files must be operator-owned and mode 0600.",
    ),
    "state_database_missing_or_unsafe": (
        "unsafe_or_missing_journal",
        "Restore the complete state backup and check database permissions. Do not create an empty journal.",
    ),
    "state_directory_symlink": (
        "unsafe_state_path",
        "Use the original state directory, not a symlink.",
    ),
    "profile_identity_changed": (
        "profile_identity_changed",
        "Restore the original profile and its matching journals. Do not edit identity or trust pins.",
    ),
    "journal_validator_mismatch": (
        "journal_validator_mismatch",
        "Use the state directory belonging to this validator hotkey.",
    ),
    "state_already_initialized": (
        "already_initialized",
        "Use status or doctor with the existing state directory; do not reinitialize it.",
    ),
    "invalid_public_hotkey": (
        "invalid_public_hotkey",
        "Provide a public SS58 hotkey address, never a private key or seed.",
    ),
    "wallet_not_configured": (
        "wallet_not_configured",
        "Configure the intended local wallet before authorizing signing.",
    ),
    "--wallet is required for explicit submission": (
        "wallet_not_configured",
        "Configure the intended local wallet before submitting.",
    ),
    "wallet does not match intended validator": (
        "wallet_identity_mismatch",
        "Select the wallet containing the configured validator hotkey.",
    ),
    "password file must be owner-only": (
        "unsafe_password_file",
        "Protect the wallet password file with mode 0600.",
    ),
    "validator has no permit": (
        "validator_permit_missing",
        "Check hotkey registration and validator permit on the configured subnet.",
    ),
    "expired mainnet authorization": (
        "authorization_expired",
        "Local signing consent expired. Review the profile and run authorize in the same state directory. Keep the journal.",
    ),
    "invalid mainnet authorization": (
        "authorization_invalid",
        "Check the profile, hotkey, version key, consent limits and clock before authorizing. Keep the journal.",
    ),
    "mainnet authorization submission budget exhausted": (
        "authorization_exhausted",
        "The authorized submission count is exhausted. Review it before renewing consent.",
    ),
    "local signing authorization file required": (
        "authorization_missing",
        "Run authorize only if you intend to permit real chain submissions.",
    ),
    "wrong_chain": (
        "wrong_chain",
        "The RPC returned an unexpected genesis hash. Stop and verify the configured endpoint.",
    ),
    "unexpected chain genesis": (
        "wrong_chain",
        "The RPC returned an unexpected genesis hash. Stop and verify the configured endpoint.",
    ),
    "unexpected_chain_genesis": (
        "wrong_chain",
        "The RPC returned an unexpected genesis hash. Stop and verify the configured endpoint.",
    ),
    "unsupported_chain_policy": (
        "unsupported_chain_policy",
        "Check the subnet tempo and required scoring version before updating this validator.",
    ),
    "immutable_file_conflict": (
        "conflicting_accounting",
        "Conflicting signed accounting was received. Preserve the state and investigate the publisher.",
    ),
    "feed_http_error": (
        "feed_http_error",
        "The accounting endpoint returned an unsupported response. Check publisher availability.",
    ),
    "document_too_large": (
        "feed_too_large",
        "The accounting document exceeds the size limit. Ask the publisher to investigate.",
    ),
    "feed_requires_https_directory_url": (
        "invalid_feed_url",
        "Use a public HTTPS directory URL ending with a slash.",
    ),
    "feed_must_be_public": (
        "invalid_feed_destination",
        "The feed must resolve only to public IP addresses.",
    ),
    "submission_policy_rejected": (
        "submission_policy_rejected",
        "The SDK rejected the transaction policy. Check fee limits and chain requirements before retrying.",
    ),
    "submission not confirmed": (
        "submission_unconfirmed",
        "Run reconcile to check finalized evidence. Do not repeat the transaction or clear the journal.",
    ),
    "outdated scoring version; even a dry-run must use a compatible version": (
        "outdated_scoring_version",
        "Update the validator's scoring version to the subnet's required version before running.",
    ),
    "outdated_version_key": (
        "outdated_scoring_version",
        "Use a scoring version at least as recent as the pinned network profile.",
    ),
    "newest closed epoch is not finalized": (
        "epoch_changed_or_missing",
        "The required closed epoch is unavailable. Wait for publication and rerun the read-only checks.",
    ),
    "epoch changed before signing; refuse stale submission": (
        "epoch_changed_before_signing",
        "No transaction was sent. The next iteration will use the newest closed epoch.",
    ),
    "invalid_recovery_evidence": (
        "invalid_recovery_evidence",
        "Finalized transaction evidence was inconsistent. Keep the journal and investigate the archive RPC.",
    ),
    "invalid_recovery_cursor": (
        "invalid_recovery_cursor",
        "Recovery progress does not match finalized chain state. Preserve the journal and check the archive RPC.",
    ),
    "recovery_block_unavailable": (
        "recovery_block_unavailable",
        "The archive RPC could not supply the recovery block. No retry is authorized.",
    ),
}


def diagnostic(exc, stage=None):
    # Exact matches only: an exception containing credentials must never be echoed.
    key = exc.args[0] if exc.args and isinstance(exc.args[0], str) else None
    if key in ERRORS:
        code, message = ERRORS[key]
    elif isinstance(exc, InvalidSignature):
        code, message = (
            "invalid_feed_signature",
            "Accounting signature verification failed. Verify the pinned signer; do not bypass verification.",
        )
    elif isinstance(exc, BlockingIOError):
        code, message = (
            "operation_in_progress",
            "Another validator operation owns the state lock. Status and doctor remain available; wait before starting a mutation.",
        )
    elif isinstance(exc, FileNotFoundError):
        code, message = (
            "required_file_missing",
            "A required local file is missing. Check the selected state directory and wallet; restore existing state rather than clearing it.",
        )
        if stage == "authorization" or (
            exc.filename and Path(exc.filename).name == "authorization.json"
        ):
            code, message = (
                "authorization_missing",
                "No local signing consent exists. Dry-run is available; use authorize only when ready to permit submissions.",
            )
    elif isinstance(exc, PermissionError):
        code, message = (
            "permission_denied",
            "Check the operator's access to the state directory and wallet files.",
        )
    elif isinstance(exc, (TimeoutError, ConnectionError)):
        code, message = (
            "network_timeout_or_disconnect",
            "The network request timed out or disconnected. Check RPC/feed connectivity; reconcile uncertain submissions before retrying.",
        )
    elif isinstance(exc, ssl.SSLError):
        code, message = (
            "tls_verification_failed",
            "Check the endpoint certificate and system clock. Do not disable TLS verification.",
        )
    elif isinstance(exc, PolicyError):
        code, message = ERRORS["submission_policy_rejected"]
    elif isinstance(exc, ChainError):
        code, message = (
            "chain_request_failed",
            "The chain request failed. Check RPC connectivity and run doctor. Reconcile any uncertain submission before retrying.",
        )
    elif isinstance(exc, json.JSONDecodeError):
        code, message = (
            "invalid_json",
            "The profile or accounting document is not valid JSON. Inspect the relevant source without sharing secrets.",
        )
    elif isinstance(exc, sqlite3.Error):
        code, message = (
            "state_database_error",
            "The journal could not be read or updated. Check disk space and the complete state backup; do not delete databases.",
        )
    else:
        code, message = (
            "validation_failed",
            "Validation could not complete. Run doctor to identify the failing stage. Preserve journals and do not retry uncertain transactions.",
        )
    result = {"state": "failed", "code": code, "message": message}
    if isinstance(exc, WalletConfigurationError):
        result["walletPaths"] = exc.paths
    if stage:
        result["stage"] = stage
    return result
