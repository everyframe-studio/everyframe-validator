# Optional automatic validator updates

The host-side updater supports **Linux Docker Compose deployments** of the
official validator image. Python/venv and PM2 installations continue using manual
upgrades; the updater does not rewrite those services. Auto-update is off until the
operator installs it and opts in. It never grants or renews signing authorization. The official mainnet treasury
address is bundled with the validator; no separate acceptance command is needed.

### Upgrading from 0.8.5 or earlier

Docker hosts on earlier versions receive `manual_upgrade_required` before any
container is stopped. This prevents old updaters from stopping a signer when
the new offline checks omit the optional authorization grant.

1. Disable the update timer and wait for any active update to finish. Reconcile
   uncertain transactions and keep the original journal and wallet.
2. Review the saved command. Services with `--submit` will sign without local
   limits. To keep the existing grant limits, add `--require-authorization`
   alongside `--submit` before restarting.
3. Upgrade the Compose service once with the official 0.8.6 image using the
   same project, state volume and wallet. Stop the old instance first.
4. Use the matching verified updater below to set up a new private updater
   directory against the running service. Keep the prior updater disabled.
   This changes the updater directory only. Never reset validator state.

Use the `auto-update.py` asset from the official GitHub Release. Download its
`SHA256SUMS`, verify the checksum, and place the reviewed script on the host.
Do not run this tool inside the validator container or mount a Docker socket there.
The release also contains `auto-update.json` describing the supported state format
and assignment policies. Older releases without that manifest cannot be installed
automatically.

## Setup

Keep your validator running. Pass its actual Compose file and **existing project
name** (see `docker compose ls`). The Compose file must match the running service,
including its command, mounts, environment and healthcheck. If you use override
files, first produce a private merged Compose file and verify it matches the
running service. Keep the updater directory outside the validator state directory.

```bash
python3 auto-update.py setup --root /opt/everyframe-validator-updater \
  --compose-file /absolute/path/compose.yaml --project YOUR_EXISTING_PROJECT --yes
python3 /opt/everyframe-validator-updater/auto-update.py check \
  --root /opt/everyframe-validator-updater
```

`setup` captures the existing configuration, image digest and version. It refuses
a different running configuration, multiple replicas, mutable/unofficial source
images, missing persistent state mount or a missing standard healthcheck. The
saved Compose snapshot is private because resolved environment values may contain
RPC credentials. Later edits to the original Compose file are not imported
automatically; review and set up a fresh updater directory to adopt them.

Run one update manually before enabling the timer:

```bash
python3 /opt/everyframe-validator-updater/auto-update.py tick \
  --root /opt/everyframe-validator-updater
sudo python3 /opt/everyframe-validator-updater/auto-update.py install-timer \
  --root /opt/everyframe-validator-updater --yes
```

The optional systemd timer checks hourly with up to ten minutes of jitter. It uses
only the public official GitHub Release API; no GitHub token is needed. This
systemd installation manages one updater per host. Additional validators can use
separate private directories and independently scheduled `tick` commands.

## Update behavior

- Stable versions only; no downgrades or automatic major-version migrations.
- Verify official HTTPS origins, release-asset hashes, `SHA256SUMS`, supported
  policies, the immutable GHCR digest and the image's reported version.
- Pull before stopping; defer if the journal has an uncertain submission.
- Preserve the reviewed startup command, wallet mounts, signing flag and volumes.
- Stop the old process gracefully, run the candidate's offline doctor against
  existing state, then start the candidate and require a fresh healthy result.
- Never run two signing processes, reset journals, restore old state, refresh
  authorization, download replacement updater code or register a wallet.

Checksums authenticate consistency with the official release over HTTPS; this
workflow does not claim a separate offline release signature. Control of the
official GitHub repository is part of the trust model.

## Status, pause and recovery

```bash
python3 /opt/everyframe-validator-updater/auto-update.py status --root /opt/everyframe-validator-updater
python3 /opt/everyframe-validator-updater/auto-update.py disable --root /opt/everyframe-validator-updater
python3 /opt/everyframe-validator-updater/auto-update.py enable --root /opt/everyframe-validator-updater --yes
journalctl -u everyframe-validator-update.service
```

A failed update retains `pending.json` and the newest validator state. If startup
fails, the candidate is stopped; it does **not** automatically downgrade a signing
validator after the new code might have accepted a new policy. A Docker timeout
leaves the marker and requires checking the daemon's actual state before another
mutation. Repeated timer calls refuse to proceed while the marker exists.

Inspect the recorded old/new image, container, health and journal. Reconcile any
uncertain transaction and select a compatible version before restarting. Do not
delete validator state or clear the pending marker until the actual deployment has
been reconciled. Once the intended image is healthy, correct `current.json` and
archive `pending.json` as an operator-reviewed recovery. Installing new code does
not renew expired signing authorization. The mainnet treasury comes from the
installed release and remains subject to on-chain identity verification.

The early v0.7.0 bootstrap recognizes v1–v3 allocation policies only. If you
installed that bootstrap, replace it once with the checksum-verified v0.8.0
`auto-update.py` from the official release before adopting v4. This is a bootstrap
compatibility gate; never clear validator state to bypass it. The replacement
must be installed while the update timer is disabled and no update is running.
