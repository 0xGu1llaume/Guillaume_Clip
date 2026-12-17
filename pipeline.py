"""Daily pipeline: scrape the website, read the CRM, match, queue proposals for review.

It never writes to the CRM: only an approval in the review app does.

    python pipeline.py            # run once
    python pipeline.py --dry-run  # print proposals, don't touch the review queue
"""
import argparse
import json
import sys
from datetime import date

import config
import scrape
from crm import CRM
from match import Matcher
from state import State


def run(dry_run: bool = False) -> dict:
    crm = CRM()
    site = scrape.scrape()
    accounts = crm.list_accounts()
    contacts = crm.list_contacts()

    parents = [a for a in accounts if a["name"] == config.PARENT_NAME]
    if len(parents) != 1:
        raise RuntimeError(f"Expected exactly one '{config.PARENT_NAME}' account, found {len(parents)}")
    parent_id = parents[0]["account_id"]

    if not site["locations"]:
        raise RuntimeError("Scraper found no locations: refusing to continue (site down or layout changed?)")

    proposals, coverage, warnings = Matcher(site["locations"], accounts, contacts, parent_id, site["complete"]).run()
    warnings = site["warnings"] + warnings

    # Keep the raw inputs of every run, so any proposal can be traced back to what we saw.
    config.SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    snap = config.SNAPSHOT_DIR / f"{date.today().isoformat()}.json"
    snap.write_text(json.dumps({"site": site, "accounts": accounts, "contacts": contacts}, indent=1), encoding="utf-8")

    summary = {
        "locations": len(site["locations"]), "stated_total": site["stated_total"],
        "accounts": len(accounts), "proposals_found": len(proposals),
        "matched_no_change": sum(1 for c in coverage if c["result"] == "ok"),
        "warnings": warnings,
        "coverage": [{"location": c["location"]["name"], "slug": c["location"]["slug"],
                      "account_id": (c["account"] or {}).get("account_id"),
                      "account_name": (c["account"] or {}).get("name"),
                      "duplicates": c.get("duplicates", []), "result": c["result"]} for c in coverage],
    }
    if dry_run:
        for p in proposals:
            print(f"[{p['kind']:15}] {p['confidence']:6} {p['title']}")
        return summary

    state = State()
    run_id = state.start_run()
    summary["queue"] = state.sync_proposals(run_id, proposals)
    state.finish_run(run_id, summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    s = run(dry_run=args.dry_run)
    print(f"Locations on website: {s['locations']} (site states {s['stated_total']}) | CRM accounts: {s['accounts']}")
    print(f"Proposals found: {s['proposals_found']} | matched with no change: {s['matched_no_change']}")
    if "queue" in s:
        q = s["queue"]
        print(f"Queue: {q['new']} new, {q['refreshed']} still pending, {q['already_decided']} already decided "
              f"(skipped), {q['obsolete']} no longer needed")
    for w in s["warnings"]:
        print(f"WARNING: {w}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
