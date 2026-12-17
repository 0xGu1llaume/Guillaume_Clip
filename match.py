"""Match website locations to CRM accounts and turn every difference into a proposal.

Nothing here writes to the CRM. Each proposal is a list of API steps plus the evidence a
reviewer needs, and the CRM values it expects to find ("before") so the executor can refuse
to write if the account changed in the meantime.
"""
import hashlib
import json

import normalize as N

NOT_ON_SITE_NOTE = "Not listed on the Bellhaven website; ownership unconfirmed, verify before re-parenting."


def _id(kind: str, key) -> str:
    # Deterministic: the same finding gets the same id on every run, so decisions stick.
    return hashlib.sha1(json.dumps([kind, key], sort_keys=True).encode()).hexdigest()[:12]


def billing_hold(acc: dict) -> bool:
    """SOP: revenue history AND outstanding AR > 0 means the old account must be preserved."""
    return (acc.get("lifetime_revenue") or 0) > 0 and (acc.get("outstanding_ar") or 0) > 0


def append_note(existing: str, text: str) -> str:
    existing = existing or ""
    if text in existing:
        return existing
    return f"{existing} | {text}" if existing else text


def money(v) -> str:
    return f"${(v or 0):,.0f}"


def addr(a: dict) -> str:
    return f"{a.get('billing_street', '')}, {a.get('billing_city', '')} {a.get('billing_state', '')} {a.get('billing_zip', '')}"


def site_addr(loc: dict) -> str:
    return f"{loc['street']}, {loc['city']} {loc['state']} {loc['zip']}"


class Matcher:
    def __init__(self, locations, accounts, contacts, parent_id, scrape_complete=True):
        self.locations = locations
        self.accounts = accounts
        self.parent_id = parent_id
        self.scrape_complete = scrape_complete
        self.by_id = {a["account_id"]: a for a in accounts}
        self.contacts = {}
        for c in contacts:
            self.contacts.setdefault(c.get("account_id"), []).append(c)
        parent_ids = {a["parent_id"] for a in accounts if a.get("parent_id")}
        # Facilities we can match against: not parent companies, not already retired as a
        # duplicate, not already superseded by a CHOW (those stay frozen for billing).
        self.pool = [
            a for a in accounts
            if a["account_id"] not in parent_ids
            and not a["name"].endswith("(Parent Account)")
            and not a.get("duplicate_of_account")
            and not a.get("chow_current_account")
        ]
        self.proposals: list[dict] = []
        self.coverage: list[dict] = []
        self.warnings: list[str] = []

    # -- helpers ---------------------------------------------------------------
    def parent_name(self, acc: dict) -> str:
        if not acc.get("parent_id"):
            return "(no parent)"
        return self.by_id.get(acc["parent_id"], {}).get("name", acc["parent_id"]).replace(" (Parent Account)", "")

    def signals(self, loc: dict, a: dict) -> dict:
        same_state = (a.get("billing_state") or "").upper() == loc["state"]
        same_city = same_state and N.city(a.get("billing_city")) == N.city(loc["city"])
        same_zip = N.zip5(a.get("billing_zip")) == N.zip5(loc["zip"])
        street_eq = bool(a.get("billing_street")) and N.street(a["billing_street"]) == N.street(loc["street"])
        admin = loc["administrator"] and any(
            N.person(c.get("name")) == N.person(loc["administrator"]) for c in self.contacts.get(a["account_id"], [])
        )
        return {
            "address": street_eq and same_state and (same_city or same_zip),
            "same_city": same_city,
            "phone": bool(N.phone(loc["phone"])) and N.phone(a.get("phone")) == N.phone(loc["phone"]),
            "admin": bool(admin),
            "name_sim": round(N.name_similarity(a["name"], loc["name"]), 2),
        }

    def evidence_for(self, loc: dict, a: dict, s: dict) -> list[str]:
        ev = []
        if s["address"]:
            ev.append(f"Address match: CRM \"{addr(a)}\" = website \"{site_addr(loc)}\"")
        elif s["same_city"]:
            ev.append(f"Same city; CRM address \"{addr(a)}\" differs from website \"{site_addr(loc)}\"")
        ev.append(f"Phone {'matches' if s['phone'] else 'differs'}: CRM {a.get('phone') or '(none)'} / website {loc['phone']}")
        if s["admin"]:
            ev.append(f"Website administrator {loc['administrator']} is a contact on this CRM account")
        ev.append(f"Name similarity {s['name_sim']:.0%}: CRM \"{a['name']}\" / website \"{loc['name']}\"")
        ev.append(f"Current parent: {self.parent_name(a)}; status {a.get('status')}; "
                  f"lifetime revenue {money(a.get('lifetime_revenue'))}, outstanding AR {money(a.get('outstanding_ar'))}")
        return ev

    def add(self, kind, category, title, *, key, steps, before, evidence, rationale,
            account=None, location=None, related=None, confidence="high"):
        self.proposals.append({
            "id": _id(kind, key),
            "kind": kind,
            "category": category,
            "title": title,
            "account_id": account["account_id"] if account else None,
            "slug": location["slug"] if location else None,
            "steps": steps,
            "before": before,
            "evidence": evidence,
            "rationale": rationale,
            "confidence": confidence,
            "site": location,
            "crm": account,
            "related": related or [],
        })

    # -- main ------------------------------------------------------------------
    def run(self):
        claimed: set[str] = set()
        for loc in self.locations:
            claimed |= self.match_location(loc)
        self.check_not_on_site(claimed)
        return self.proposals, self.coverage, self.warnings

    def match_location(self, loc: dict) -> set[str]:
        cands = []
        for a in self.pool:
            s = self.signals(loc, a)
            # An address match is the primary key. Inside the same city, a matching phone or
            # administrator also counts (catches PO-box billing addresses). Name alone never does.
            if s["address"] or (s["same_city"] and (s["phone"] or s["admin"])):
                cands.append((a, s))

        primary, mapped, unknown = N.map_care(loc["care_offerings"])
        if unknown:
            self.warnings.append(f"{loc['name']}: unknown care offering(s) {unknown}")

        if not cands:
            self.propose_create(loc, primary, mapped)
            self.coverage.append({"location": loc, "account": None, "result": "new"})
            return set()

        # Survivor: the account we keep. Prefer one already under Bellhaven, then the one the
        # website's own data points to (administrator, phone), then active, billed, best name.
        def rank(item):
            a, s = item
            return (a.get("parent_id") == self.parent_id, s["admin"], s["phone"], a.get("status") == "Active",
                    (a.get("lifetime_revenue") or 0) > 0, s["name_sim"], a["account_id"])

        cands.sort(key=rank, reverse=True)
        survivor, s_sig = cands[0]
        losers = cands[1:]
        before_count = len(self.proposals)
        ev = self.evidence_for(loc, survivor, s_sig)
        ev.append(f"Website page: {loc['url']} (found via {loc['found_via']})")
        # High: address match, or both phone and administrator match inside the city. Otherwise medium.
        confidence = "high" if s_sig["address"] or (s_sig["phone"] and s_sig["admin"]) else "medium"
        group_ev = []
        if losers:
            group_ev.append(f"{len(cands)} CRM accounts share this location; kept {survivor['account_id']} "
                            f"(ranked by: under Bellhaven, administrator contact, phone, active, billing history, name)")
            for a, s in cands:
                group_ev.append(
                    f"At this location: {a['name']} [{a['account_id']}] · {self.parent_name(a)} · {a.get('status')} · "
                    f"admin contact {'yes' if s['admin'] else 'no'} · phone {'matches' if s['phone'] else 'differs'} · "
                    f"revenue ${(a.get('lifetime_revenue') or 0):,.0f} / AR ${(a.get('outstanding_ar') or 0):,.0f} · "
                    f"name {s['name_sim']:.0%}" + ("  ← kept" if a is survivor else ""))
            if rank(cands[0])[:5] == rank(cands[1])[:5]:
                confidence = "medium"
                group_ev.append("Medium confidence: the accounts tie on every strong signal (parent, administrator, "
                                "phone, status, billing); the survivor was picked on name similarity. Reviewer should confirm.")
            ev += group_ev

        chow = False
        if survivor.get("parent_id") != self.parent_id:
            chow = billing_hold(survivor)
            self.propose_parent_change(loc, survivor, ev, primary, mapped, losers)
        if not chow:
            self.propose_field_fixes(loc, survivor, ev, primary, mapped)
            for loser, l_sig in losers:
                self.propose_duplicate(loc, survivor, loser, l_sig, group_ev)
        for p in self.proposals[before_count:]:
            if p["confidence"] == "high":
                p["confidence"] = confidence

        self.coverage.append({
            "location": loc, "account": survivor,
            "duplicates": [l["account_id"] for l, _ in losers],
            "result": "changes" if len(self.proposals) > before_count else "ok",
        })
        return {a["account_id"] for a, _ in cands}

    # -- proposal builders -----------------------------------------------------
    def new_account_fields(self, loc, primary, mapped, extra_note=""):
        note = "Created from the Bellhaven website listing"
        if len(mapped) > 1:
            note = append_note(note, f"Website care offerings: {'; '.join(loc['care_offerings'])}")
        if extra_note:
            note = append_note(note, extra_note)
        fields = {
            "name": loc["name"], "parent_id": self.parent_id,
            "billing_street": loc["street"], "billing_city": loc["city"],
            "billing_state": loc["state"], "billing_zip": loc["zip"],
            "phone": loc["phone"], "status": "Active", "note": note,
        }
        if primary:
            fields["care_type"] = primary
        return fields

    def propose_create(self, loc, primary, mapped):
        ev = [f"No CRM account at \"{site_addr(loc)}\": searched all {len(self.pool)} facility accounts by "
              f"normalized street + city/zip, and by phone/administrator within {loc['city']}, {loc['state']}",
              f"Website page: {loc['url']} (found via {loc['found_via']})"]
        confidence = "high"
        near = []
        for a in self.pool:
            sim = N.core_name_similarity(a["name"], loc["name"])
            same_city = N.city(a.get("billing_city")) == N.city(loc["city"]) and a.get("billing_state") == loc["state"]
            if sim >= 0.75 or same_city:
                near.append((same_city, sim, a))
        for same_city, sim, a in sorted(near, key=lambda x: (x[0], x[1]), reverse=True)[:4]:
            ev.append(f"Checked and ruled out: \"{a['name']}\" at {addr(a)} under {self.parent_name(a)} "
                      f"(name similarity {sim:.0%}; {'same city but different street, phone and administrator' if same_city else 'different location'})")
            if same_city and sim >= 0.5:
                confidence = "medium"
                ev.append("Medium confidence: a similarly named account exists in the same city. Its address, phone and "
                          "administrator all differ, so it is treated as a different facility; reviewer should confirm.")
        self.add("create", "new", f"Create account: {loc['name']} ({loc['city']}, {loc['state']})",
                 key=[loc["slug"]], location=loc, confidence=confidence,
                 steps=[{"op": "create", "ref": "new", "fields": self.new_account_fields(loc, primary, mapped)}],
                 before={}, evidence=ev,
                 rationale="Listed on the Bellhaven website but no CRM account exists, so it gets a new account under Bellhaven.")

    def propose_parent_change(self, loc, acc, ev, primary, mapped, losers):
        old_parent = self.parent_name(acc)
        guard = {f: acc.get(f) for f in ("parent_id", "lifetime_revenue", "outstanding_ar", "chow_current_account")}
        if billing_hold(acc):
            sop = (f"SOP: revenue history ({money(acc['lifetime_revenue'])}) AND outstanding AR "
                   f"({money(acc['outstanding_ar'])}) > 0, so the old account is preserved untouched; a new account "
                   f"is created under Bellhaven and the old one points to it via chow_current_account.")
            if losers:
                sop += " Other accounts at this address will be resolved on the next run, against the new account."
            self.add("chow", "fix", f"Change of ownership: {acc['name']} ({old_parent} → Bellhaven), billing hold",
                     key=[acc["account_id"], loc["slug"]], account=acc, location=loc,
                     steps=[
                         {"op": "create", "ref": "new", "fields": self.new_account_fields(
                             loc, primary, mapped, extra_note=f"Change of ownership from {acc['account_id']} ({old_parent})")},
                         {"op": "patch", "account_id": acc["account_id"], "fields": {"chow_current_account": "$new"}},
                     ],
                     before={acc["account_id"]: guard}, evidence=ev, rationale=sop)
        else:
            reason = ("no revenue history" if not (acc.get("lifetime_revenue") or 0) > 0 else "no outstanding AR")
            fields = {"parent_id": self.parent_id}
            if acc.get("status") != "Active":
                fields["status"] = "Active"
            rationale = (f"Listed on the Bellhaven website but parented to {old_parent}. SOP: {reason}, "
                         f"so the existing account is re-parented directly.")
            self.add("reparent", "fix", f"Re-parent: {acc['name']} ({old_parent} → Bellhaven)",
                     key=[acc["account_id"], self.parent_id], account=acc, location=loc,
                     steps=[{"op": "patch", "account_id": acc["account_id"], "fields": fields}],
                     before={acc["account_id"]: guard}, evidence=ev, rationale=rationale)

    def propose_field_fixes(self, loc, acc, ev, primary, mapped):
        aid = acc["account_id"]
        if acc["name"] != loc["name"]:
            self.add("rename", "fix", f"Rename: \"{acc['name']}\" → \"{loc['name']}\"",
                     key=[aid, loc["name"]], account=acc, location=loc,
                     steps=[{"op": "patch", "account_id": aid, "fields": {"name": loc["name"]}}],
                     before={aid: {"name": acc["name"]}}, evidence=ev,
                     rationale="The website is the source of truth for the community's current name.")

        diff = {}
        if N.street(acc.get("billing_street")) != N.street(loc["street"]):
            diff["billing_street"] = loc["street"]
        if N.city(acc.get("billing_city")) != N.city(loc["city"]):
            diff["billing_city"] = loc["city"]
        if (acc.get("billing_state") or "").upper() != loc["state"]:
            diff["billing_state"] = loc["state"]
        if N.zip5(acc.get("billing_zip")) != N.zip5(loc["zip"]):
            diff["billing_zip"] = loc["zip"]
        if diff:
            why = []
            if "billing_street" in diff and N.is_po_box(acc.get("billing_street")):
                why.append("CRM has a PO box, website has the street address")
            changes = ", ".join(f"{k.replace('billing_', '')} \"{acc.get(k)}\" → \"{v}\"" for k, v in diff.items())
            self.add("address", "fix", f"Fix address: {acc['name']} ({changes})",
                     key=[aid, diff], account=acc, location=loc,
                     steps=[{"op": "patch", "account_id": aid, "fields": diff}],
                     before={aid: {k: acc.get(k) for k in diff}}, evidence=ev,
                     rationale="; ".join(why) or "Address differs from the website beyond formatting "
                               "(abbreviations like Rd/Road are treated as equal and not changed).")

        # care_type is only overwritten when it is empty or contradicts the website. If the CRM value
        # is one of the offerings it is not wrong, just incomplete: keep it and record the full list in the note.
        fields = {}
        current = acc.get("care_type") or ""
        if primary and current not in mapped:
            fields["care_type"] = primary
        if len(mapped) > 1:
            text = f"Website care offerings: {'; '.join(loc['care_offerings'])}"
            new_note = append_note(acc.get("note"), text)
            if new_note != (acc.get("note") or ""):
                fields["note"] = new_note
        if fields:
            if "care_type" in fields:
                title = f"Care type: {acc['name']} ({current or '(empty)'} → {primary})"
                rationale = (f"The CRM value ({current or 'empty'}) is not among the website's offerings, so it is "
                             f"replaced. With several offerings, care_type takes the highest level of care "
                             f"(Skilled Nursing > Memory Care > Assisted Living > Independent Living); "
                             f"the full list goes in the note.")
            else:
                title = f"Care offerings note: {acc['name']} (keep {current}, record all offerings)"
                rationale = (f"The CRM value ({current}) is one of the website's offerings, so it is correct and kept. "
                             f"The other offerings are recorded in the note rather than overwriting a correct value.")
            self.add("care_type", "fix", title,
                     key=[aid, fields.get("care_type"), mapped], account=acc, location=loc,
                     steps=[{"op": "patch", "account_id": aid, "fields": fields}],
                     before={aid: {k: acc.get(k) for k in fields}},
                     evidence=ev + [f"Website care offerings: {', '.join(loc['care_offerings'])}"],
                     rationale=rationale)

    def propose_duplicate(self, loc, survivor, loser, sig, group_ev=()):
        lid, sid = loser["account_id"], survivor["account_id"]
        ev = self.evidence_for(loc, loser, sig) + [
            f"Survivor: {sid} \"{survivor['name']}\" under {self.parent_name(survivor)}"] + list(group_ev)
        if (loser.get("outstanding_ar") or 0) > 0:
            note = append_note(loser.get("note"), f"Possible duplicate of {sid}; has outstanding AR so not inactivated")
            self.add("duplicate_review", "duplicate", f"Possible duplicate with open AR: {loser['name']} (flag for review)",
                     key=[lid, sid], account=loser, location=loc, related=[sid], confidence="medium",
                     steps=[{"op": "patch", "account_id": lid, "fields": {"status": "Needs Review", "note": note}}],
                     before={lid: {"status": loser.get("status"), "note": loser.get("note"), "duplicate_of_account": ""}},
                     evidence=ev, rationale="Same facility as the survivor, but it carries outstanding AR, "
                                            "so billing should decide before it is inactivated.")
            return
        note = append_note(loser.get("note"), f"Duplicate of {sid} ({loc['name']}, same address)")
        steps = [{"op": "patch", "account_id": lid, "fields": {
            "status": "Inactive", "duplicate_of_account": sid, "note": note}}]
        rationale = ("No merge or delete in the API: the losing copy is marked Inactive and points to the surviving "
                     "account via duplicate_of_account.")
        # Contacts would otherwise be stranded on an inactive account: move them to the survivor.
        moved = [c for c in self.contacts.get(lid, []) if c.get("is_active", True)]
        for c in moved:
            steps.append({"op": "patch_contact", "contact_id": c["contact_id"], "fields": {"account_id": sid}})
            ev.append(f"Contact {c['name']} ({c.get('title') or 'no title'}) moves from {lid} to the survivor {sid}")
        if moved:
            rationale += f" Its {len(moved)} contact(s) move to the survivor so nobody is left on a retired account."
        self.add("duplicate", "duplicate",
                 f"Duplicate: {loser['name']} [{lid}, {self.parent_name(loser)}] → keep {survivor['name']} [{sid}]",
                 key=[lid, sid], account=loser, location=loc, related=[sid],
                 steps=steps,
                 before={lid: {"status": loser.get("status"), "duplicate_of_account": loser.get("duplicate_of_account") or "",
                               "note": loser.get("note")}},
                 evidence=ev, rationale=rationale)

    def check_not_on_site(self, claimed: set[str]):
        if not self.scrape_complete:
            self.warnings.append("Scrape looked incomplete, so 'not on website' checks were skipped this run")
            return
        for a in self.pool:
            if a.get("parent_id") != self.parent_id or a["account_id"] in claimed or a.get("status") == "Inactive":
                continue
            aid = a["account_id"]
            ev = [f"Under Bellhaven in the CRM, but no website community matches its address \"{addr(a)}\", "
                  f"phone or administrator (website lists {len(self.locations)} communities)",
                  f"Status {a.get('status')}; lifetime revenue {money(a.get('lifetime_revenue'))}, "
                  f"outstanding AR {money(a.get('outstanding_ar'))}"]
            owner = next((b for b in self.pool if b["account_id"] != aid and b.get("parent_id")
                          and b["parent_id"] != self.parent_id
                          and N.street(b.get("billing_street")) == N.street(a.get("billing_street"))
                          and N.zip5(b.get("billing_zip")) == N.zip5(a.get("billing_zip"))), None)
            if owner:
                ev.append(f"Another account at the same address: {owner['account_id']} \"{owner['name']}\" "
                          f"under {self.parent_name(owner)}, so the facility appears to have changed owner")
                if billing_hold(a):
                    rationale = (f"SOP: revenue history and outstanding AR > 0, so this account is left exactly as is "
                                 f"and chow_current_account points to the new owner's existing account "
                                 f"({owner['account_id']}). No new account is created, since one already exists.")
                    self.add("chow_existing", "not_on_site",
                             f"Sold: {a['name']} → now {self.parent_name(owner)} (billing hold, link CHOW)",
                             key=[aid, owner["account_id"]], account=a, related=[owner["account_id"]],
                             steps=[{"op": "patch", "account_id": aid, "fields": {"chow_current_account": owner["account_id"]}}],
                             before={aid: {f: a.get(f) for f in ("parent_id", "lifetime_revenue", "outstanding_ar", "chow_current_account")}},
                             evidence=ev, rationale=rationale)
                else:
                    note = append_note(a.get("note"), f"Duplicate of {owner['account_id']} (facility now under {self.parent_name(owner)})")
                    rationale = ("No billing hold, and the new owner already has an account for this facility, so "
                                 "re-parenting would create a duplicate: this copy is retired instead.")
                    self.add("duplicate", "not_on_site", f"Sold: {a['name']} → duplicate of {owner['name']}",
                             key=[aid, owner["account_id"]], account=a, related=[owner["account_id"]],
                             steps=[{"op": "patch", "account_id": aid, "fields": {
                                 "status": "Inactive", "duplicate_of_account": owner["account_id"], "note": note}}],
                             before={aid: {"status": a.get("status"), "duplicate_of_account": "", "note": a.get("note")}},
                             evidence=ev, rationale=rationale)
                continue
            if a.get("status") == "Needs Review" and NOT_ON_SITE_NOTE in (a.get("note") or ""):
                continue
            rationale = ("No longer on the website and no evidence of who owns it now. Marked Needs Review rather "
                         "than Inactive or re-parented: we only know Bellhaven stopped listing it, not that it closed.")
            self.add("not_on_site", "not_on_site", f"Not on website: {a['name']} ({a.get('billing_city')}, {a.get('billing_state')})",
                     key=[aid], account=a, confidence="medium",
                     steps=[{"op": "patch", "account_id": aid, "fields": {
                         "status": "Needs Review", "note": append_note(a.get("note"), NOT_ON_SITE_NOTE)}}],
                     before={aid: {"status": a.get("status"), "note": a.get("note")}},
                     evidence=ev, rationale=rationale)
