"""Local review app: approve or reject each proposed CRM change.

    python app.py      ->  http://127.0.0.1:5000

Nothing is written to the CRM unless a reviewer clicks Approve.
"""
import json
import threading

from flask import Flask, flash, redirect, render_template, request, url_for

import config
import executor
import pipeline
from crm import CRM, CRMError
from state import State

app = Flask(__name__)
app.secret_key = "local-review-app"
state = State()
write_lock = threading.Lock()  # one CRM write at a time

TABS = [("pending", "Pending"), ("applied", "Applied"), ("rejected", "Rejected"), ("stale", "Stale"),
        ("failed", "Failed"), ("obsolete", "Obsolete"), ("all", "All")]
KIND_LABELS = {
    "create": "New account", "rename": "Rename", "address": "Address fix", "care_type": "Care type",
    "reparent": "Re-parent", "chow": "CHOW", "chow_existing": "CHOW (sold)", "duplicate": "Duplicate",
    "duplicate_review": "Possible duplicate", "not_on_site": "Not on website",
}


def account_names() -> dict:
    """id -> name, from the latest pipeline snapshot (for readable parent / duplicate ids)."""
    snaps = sorted(config.SNAPSHOT_DIR.glob("*.json"))
    if not snaps:
        return {}
    data = json.loads(snaps[-1].read_text(encoding="utf-8"))
    return {a["account_id"]: a["name"] for a in data["accounts"]}


def describe(value, names):
    if isinstance(value, str) and value in names:
        return f"{names[value]} ({value})"
    if isinstance(value, str) and value.startswith("$"):
        return "(id of the account created above)"
    return value


def change_rows(p: dict, names: dict) -> list[dict]:
    """Flatten a proposal's steps into rows of: target | field | current | proposed."""
    rows = []
    crm = p.get("crm") or {}
    for step in p["steps"]:
        if step["op"] == "create":
            for k, v in step["fields"].items():
                rows.append({"target": "NEW account", "field": k, "before": "", "after": describe(v, names)})
        elif step["op"] == "patch":
            aid = step["account_id"]
            before = p["before"].get(aid, {})
            for k, v in step["fields"].items():
                cur = before.get(k, crm.get(k) if crm.get("account_id") == aid else "")
                rows.append({"target": f"{names.get(aid, '')} ({aid})", "field": k,
                             "before": describe(cur, names), "after": describe(v, names)})
        elif step["op"] == "patch_contact":
            rows.append({"target": f"contact {step['contact_id']}", "field": "account_id",
                         "before": describe(p["account_id"], names), "after": describe(step["fields"]["account_id"], names)})
    return rows


@app.route("/")
def index():
    tab = request.args.get("tab", "pending")
    conf = request.args.get("conf", "all")
    names = account_names()
    items = state.list(tab)
    conf_counts = {"all": len(items)}
    for it in items:
        conf_counts[it["confidence"]] = conf_counts.get(it["confidence"], 0) + 1
    if conf != "all":
        items = [it for it in items if it["confidence"] == conf]
    # Demo aid: ?pin=<id>[,<id>] shows those cards right under the top card, so they are easy to reach.
    pin = request.args.get("pin", "")
    pinned_ids = [x.strip().lstrip("#") for x in pin.split(",") if x.strip()]
    if pinned_ids:
        pinned = sorted((it for it in items if it["id"] in pinned_ids), key=lambda it: pinned_ids.index(it["id"]))
        rest = [it for it in items if it["id"] not in pinned_ids]
        items = rest[:1] + pinned + rest[1:]
    for it in items:
        it["rows"] = change_rows(it["payload"], names)
        it["kind_label"] = KIND_LABELS.get(it["kind"], it["kind"])
    return render_template("index.html", tab=tab, tabs=TABS, items=items, counts=state.counts(),
                           conf=conf, conf_counts=conf_counts, pin=pin,
                           last_run=state.last_run(), names=names, crm_browser=config.CRM_BROWSER_URL,
                           parent_name=config.PARENT_NAME)


SUMMARY_COLUMNS = [("owner", "Owner / parent"), ("name", "Name"), ("address", "Address"),
                   ("care", "Care type"), ("duplicates", "Duplicates to retire")]
KIND_COLUMN = {"reparent": "owner", "chow": "owner", "create": "owner", "chow_existing": "owner",
               "not_on_site": "owner", "rename": "name", "address": "address", "care_type": "care",
               "duplicate": "duplicates", "duplicate_review": "duplicates"}


def short_label(p: dict, names: dict) -> str:
    """One-line description of a proposal, for a summary cell."""
    pl, crm = p["payload"], p["payload"].get("crm") or {}
    fields = pl["steps"][0].get("fields", {})
    old_parent = (crm.get("parent_name") or "no parent").replace(" (Parent Account)", "")
    if p["kind"] == "reparent":
        return f"{old_parent} → Bellhaven"
    if p["kind"] == "chow":
        return f"CHOW: {old_parent} account kept, new account under Bellhaven"
    if p["kind"] == "create":
        return "New account under Bellhaven"
    if p["kind"] == "chow_existing":
        target = fields.get("chow_current_account", "")
        return f"Sold: CHOW link → {names.get(target, target)}"
    if p["kind"] == "not_on_site":
        return "Set Needs Review"
    if p["kind"] == "rename":
        return f"→ {fields['name']}"
    if p["kind"] == "address":
        return ", ".join(f"{k.replace('billing_', '')} → {v}" for k, v in fields.items())
    if p["kind"] == "care_type":
        if "care_type" not in fields:
            return f"Keep {crm.get('care_type')}, add offerings note"
        return f"{crm.get('care_type') or '(empty)'} → {fields['care_type']}"
    if p["kind"] in ("duplicate", "duplicate_review"):
        return f"{crm.get('name')} ({old_parent})"
    return p["title"]


@app.route("/summary")
def summary():
    names = account_names()
    last_run = state.last_run()
    proposals = [p for p in state.list("all") if p["status"] != "obsolete"]
    by_slug, extra = {}, {}
    for p in proposals:
        cell = {"id": p["id"], "status": p["status"], "label": short_label(p, names)}
        col = KIND_COLUMN.get(p["kind"], "owner")
        if p["slug"]:
            by_slug.setdefault(p["slug"], {}).setdefault(col, []).append(cell)
        else:  # CRM accounts that are not on the website
            extra.setdefault(p["account_id"], {"account": p["payload"]["crm"], "cols": {}})["cols"] \
                .setdefault(col, []).append(cell)

    def row_status(cols):
        cells = [c for cs in cols.values() for c in cs]
        open_ = sum(c["status"] in ("pending", "failed", "stale") for c in cells)
        if not cells:
            return "no change", "high"
        return (f"{open_} to review", "medium") if open_ else ("done", "applied")

    rows = []
    for c in (last_run or {}).get("summary", {}).get("coverage", []):
        cols = by_slug.get(c["slug"], {})
        label, css = row_status(cols)
        rows.append({"facility": c["location"], "slug": c["slug"], "account": c["account_name"],
                     "account_id": c["account_id"], "cols": cols, "overall": label, "css": css})
    extra_rows = []
    for aid, e in extra.items():
        label, css = row_status(e["cols"])
        extra_rows.append({"facility": e["account"]["name"], "account_id": aid,
                           "where": f"{e['account'].get('billing_city')}, {e['account'].get('billing_state')}",
                           "cols": e["cols"], "overall": label, "css": css})
    return render_template("summary.html", rows=rows, extra_rows=extra_rows, columns=SUMMARY_COLUMNS,
                           last_run=last_run, counts=state.counts(), tabs=TABS, tab="summary",
                           crm_browser=config.CRM_BROWSER_URL)


@app.route("/audit")
def audit():
    return render_template("audit.html", rows=state.audit(), counts=state.counts(), tabs=TABS, tab="audit",
                           last_run=state.last_run())


@app.post("/proposals/<pid>/approve")
def approve(pid):
    tab = request.form.get("tab", "pending")
    with write_lock:
        row = state.get(pid)
        if not row or row["status"] not in ("pending", "failed"):
            flash(f"Proposal {pid} is not open for approval (status: {row and row['status']})", "error")
            return redirect(url_for("index", tab=tab, conf=request.form.get("conf", "all"), pin=request.form.get("pin") or None))
        state.log(pid, "approved", request.form.get("comment", ""))
        try:
            result = executor.apply(state, CRM(), pid)
            state.set_status(pid, "applied", result=result, comment=request.form.get("comment") or None)
            state.log(pid, "applied", result)
            flash(f"Applied: {row['title']}", "ok")
        except executor.StaleProposal as e:
            state.set_status(pid, "stale", error=str(e))
            state.log(pid, "stale", str(e))
            flash(f"Not written, the CRM changed since the last run: {e}. Re-run the pipeline to refresh.", "error")
        except (CRMError, RuntimeError, ValueError) as e:
            state.set_status(pid, "failed", error=str(e))
            state.log(pid, "failed", str(e))
            flash(f"Failed: {e}", "error")
    return redirect(url_for("index", tab=tab, conf=request.form.get("conf", "all"), pin=request.form.get("pin") or None) + f"#p-{pid}")


@app.post("/proposals/<pid>/reject")
def reject(pid):
    tab = request.form.get("tab", "pending")
    row = state.get(pid)
    if not row or row["status"] not in ("pending", "failed", "stale"):
        flash(f"Proposal {pid} is not open (status: {row and row['status']})", "error")
    else:
        comment = request.form.get("comment") or None
        state.set_status(pid, "rejected", comment=comment)
        state.log(pid, "rejected", comment or "")
        flash(f"Rejected: {row['title']}", "ok")
    return redirect(url_for("index", tab=tab, conf=request.form.get("conf", "all"), pin=request.form.get("pin") or None))


@app.post("/run")
def run_pipeline():
    try:
        s = pipeline.run()
        q = s["queue"]
        flash(f"Pipeline ran: {s['locations']} locations, {s['proposals_found']} findings: {q['new']} new, "
              f"{q['refreshed']} still pending, {q['already_decided']} already decided, {q['obsolete']} no longer needed", "ok")
    except Exception as e:  # surface any failure to the reviewer rather than a stack trace
        flash(f"Pipeline failed: {e}", "error")
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
