import asyncio
from datetime import datetime, timezone
import json
import sqlite3
import sys
import time

import pytest

from everyframe_validator import cli, runner
from everyframe_validator.core.chain_scope import DAY_MS, anniversary_ms, check_authorization, scope
from everyframe_validator.diagnostics import diagnostic
from everyframe_validator.doctor import doctor
from everyframe_validator.state import atomic_json, authorization_summary, journal_rows


def issue(profile, monkeypatch, capsys, *options):
    root, config = profile
    with monkeypatch.context() as patch:
        patch.setattr(sys, "argv", ["validator", "authorize", "--state-dir", str(root), *options])
        patch.setattr(cli, "checked_wallet", lambda c: c == config or pytest.fail("profile changed"))
        cli.main()
    result = json.loads(capsys.readouterr().out)
    assert result["submittedTransaction"] is False
    path = root / "authorization.json"
    assert path.stat().st_mode & 0o777 == 0o600
    grant = check_authorization(path, scope(config["network"]), config["validatorHotkey"], config["versionKey"])
    assert (grant["expiresAt"], grant["maxSubmissions"]) == (result["expiresAt"], result["maxSubmissions"])
    return grant


def test_short_to_default_renewal_preserves_journal(profile, monkeypatch, capsys):
    root, _ = profile
    first = issue(profile, monkeypatch, capsys, "--days", "30", "--yes")
    assert first["expiresAt"] - first["issuedAt"] == 30 * DAY_MS
    assert first["maxSubmissions"] == 1000
    with sqlite3.connect(root / "journal.db") as db:
        db.execute("INSERT INTO weight_runs VALUES(?,?,?,NULL)",
                   ("attempt", "unknown", json.dumps({"authorizationId": first["id"]})))
    journal = (root / "journal.db").read_bytes()
    grant = issue(profile, monkeypatch, capsys, "--yes")
    assert grant["id"] != first["id"]
    assert grant["expiresAt"] == anniversary_ms(grant["issuedAt"], 10)
    assert grant["maxSubmissions"] == 100_000
    assert (root / "journal.db").read_bytes() == journal
    assert journal_rows(root)[0]["state"] == "unknown"
    report = asyncio.run(doctor(root, offline=True, require_authorization=True))
    assert not next(c for c in report["checks"] if c["name"] == "journal")["ok"]
    auth = next(c for c in report["checks"] if c["name"] == "authorization")
    assert auth["ok"] and auth["remainingSubmissions"] == 100_000 and "warning" not in auth


@pytest.mark.parametrize("options, years, limit", [
    ([], 10, 100_000),
    (["--max-submissions", "135"], 10, 135),
    (["--years", "2"], 2, 20_000),
    (["--years", "10"], 10, 100_000),
])
def test_new_grant_term_and_budget(profile, monkeypatch, capsys, options, years, limit):
    grant = issue(profile, monkeypatch, capsys, *options, "--yes")
    assert grant["expiresAt"] == anniversary_ms(grant["issuedAt"], years)
    assert grant["maxSubmissions"] == limit


@pytest.mark.parametrize("options", [
    [], ["--days", "0", "--yes"], ["--days", "366", "--yes"], ["--max-submissions", "0", "--yes"],
    ["--years", "10"], ["--years", "11", "--yes"], ["--years", "0", "--yes"],
    ["--years", "10", "--days", "30", "--yes"], ["--years", "10", "--max-submissions", "0", "--yes"],
])
def test_invalid_renewal_keeps_old_grant(profile, monkeypatch, capsys, options):
    initial = issue(profile, monkeypatch, capsys, "--yes")
    with pytest.raises(SystemExit) as exc:
        issue(profile, monkeypatch, capsys, *options)
    assert exc.value.code == 2
    assert json.loads((profile[0] / "authorization.json").read_text()) == initial


def test_utc_leap_day_and_exact_expiry(profile, monkeypatch, capsys):
    root, c = profile
    grant = issue(profile, monkeypatch, capsys, "--years", "10", "--yes")
    path = root / "authorization.json"
    args = path, scope(c["network"]), c["validatorHotkey"], c["versionKey"]
    start = int(datetime(2028, 2, 29, 23, 59, tzinfo=timezone.utc).timestamp()) * 1000 + 375
    end = int(datetime(2038, 2, 28, 23, 59, tzinfo=timezone.utc).timestamp()) * 1000 + 375
    assert anniversary_ms(start, 10) == end
    grant.update(issuedAt=start, expiresAt=end)
    atomic_json(path, grant)
    assert check_authorization(*args, now=end - 1) == grant
    with pytest.raises(ValueError) as expired:
        check_authorization(*args, now=end)
    assert diagnostic(expired.value)["code"] == "authorization_expired"
    for edit in [{"expiresAt": end + 1}, {"issuedAt": start + 1}, {"validatorHotkey": "other"},
                 {"versionKey": -1}, {"expiresAt": None}]:
        atomic_json(path, {**grant, **edit})
        with pytest.raises(ValueError) as invalid:
            check_authorization(*args, now=start)
        assert diagnostic(invalid.value)["code"] == "authorization_invalid"
    del grant["issuedAt"]
    atomic_json(path, grant)
    with pytest.raises(ValueError, match="invalid"):
        check_authorization(*args, now=start)


def test_low_budget_and_expiry_warnings(profile, monkeypatch, capsys):
    consent = issue(profile, monkeypatch, capsys, "--years", "10", "--max-submissions", "101", "--yes")
    assert "warning" not in authorization_summary(consent, [])
    row = {"state": "finalized", "record": {"authorizationId": consent["id"]}}
    assert authorization_summary(consent, [row])["warning"] == "authorization_renewal_due"
    assert "warning" not in authorization_summary(consent, [{**row, "state": "not_submitted"}])
    with pytest.raises(ValueError, match="budget exhausted"):
        authorization_summary(consent, [row] * 101)
    consent["expiresAt"] = int(time.time() * 1000) + 7 * DAY_MS
    assert authorization_summary(consent, [])["warning"] == "authorization_renewal_due"


def test_loop_deduplicates_but_rechecks_without_restart(profile, monkeypatch, capsys):
    root, c = profile
    consent = issue(profile, monkeypatch, capsys, "--yes")
    path = root / "authorization.json"
    atomic_json(path, {**consent, "issuedAt": 1, "expiresAt": 2})
    checks = []

    async def tick(*args, **kwargs):
        checks.append(True)
        if len(checks) == 6:
            raise asyncio.CancelledError
        if len(checks) == 3:
            atomic_json(path, consent)
        check_authorization(path, scope(c["network"]), c["validatorHotkey"], c["versionKey"])
        if len(checks) == 4:
            # Simulate another expiry following successful recovery.
            atomic_json(path, {**consent, "issuedAt": 1, "expiresAt": 2})
        return {"state": "waiting"}

    monkeypatch.setattr(runner, "tick", tick)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(asyncio.wait_for(runner.run(root, submit=True, interval=0, require_authorization=True), timeout=1))
    logs = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r.get("code", r["state"]) for r in logs] == [
        "authorization_expired", "waiting", "waiting", "authorization_expired"]
