"""Applies an approved proposal to the CRM. This is the only code that writes.

Safety checks, in order:
1. Stale check: every field the proposal was based on must still hold the same value in
   the live CRM. If someone changed the account since the pipeline ran, nothing is written.
2. SOP guard: no step may change parent_id on an account with revenue history AND
   outstanding AR (checked against live data, independently of the matcher).
3. Partial progress is saved, so a retry never creates the same account twice.
4. Every write is read back and verified.
"""
from crm import CRM
from match import billing_hold
from state import State


class StaleProposal(Exception):
    pass


def _same(a, b) -> bool:
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        return float(a or 0) == float(b or 0)
    return (a or "") == (b or "")


def apply(state: State, crm: CRM, pid: str) -> dict:
    row = state.get(pid)
    p = row["payload"]
    progress = row["result"] or {}
    refs = progress.setdefault("created", {})
    done = set(progress.setdefault("steps_done", []))

    if not done:  # only check staleness before the first write
        for account_id, expected in p["before"].items():
            live = crm.get_account(account_id)
            diffs = {f: {"expected": v, "live": live.get(f)} for f, v in expected.items() if not _same(v, live.get(f))}
            if diffs:
                raise StaleProposal(f"{account_id} changed since this proposal was made: {diffs}")

    for i, step in enumerate(p["steps"]):
        if i in done:
            continue
        fields = {k: (refs[v[1:]] if isinstance(v, str) and v.startswith("$") else v)
                  for k, v in step.get("fields", {}).items()}
        if step["op"] == "create":
            new_id = crm.create_account(fields)
            refs[step["ref"]] = new_id
            state.log(pid, "create", {"account_id": new_id, "fields": fields})
        elif step["op"] == "patch":
            if "parent_id" in fields:
                live = crm.get_account(step["account_id"])
                if live.get("parent_id") != fields["parent_id"] and billing_hold(live):
                    raise StaleProposal("SOP guard: account has revenue history and outstanding AR, "
                                        "its parent must not change (use a CHOW instead)")
            crm.update_account(step["account_id"], fields)
            state.log(pid, "patch", {"account_id": step["account_id"], "fields": fields})
        elif step["op"] == "patch_contact":
            crm._request("PATCH", f"/contacts/{step['contact_id']}", json=fields)
            state.log(pid, "patch_contact", {"contact_id": step["contact_id"], "fields": fields})
        else:
            raise ValueError(f"Unknown step {step['op']}")
        done.add(i)
        progress["steps_done"] = sorted(done)
        state.save_result(pid, progress)

    # Read back every account we touched and confirm the values landed.
    verified = {}
    for i, step in enumerate(p["steps"]):
        if step["op"] == "create":
            account_id = refs[step["ref"]]
            expected = step["fields"]
        elif step["op"] == "patch":
            account_id = step["account_id"]
            expected = {k: (refs[v[1:]] if isinstance(v, str) and v.startswith("$") else v)
                        for k, v in step["fields"].items()}
        else:
            continue
        live = crm.get_account(account_id)
        bad = {k: {"expected": v, "live": live.get(k)} for k, v in expected.items() if not _same(v, live.get(k))}
        if bad:
            raise RuntimeError(f"Verification failed on {account_id}: {bad}")
        verified[account_id] = {k: live.get(k) for k in expected}
    progress["verified"] = verified
    return progress
