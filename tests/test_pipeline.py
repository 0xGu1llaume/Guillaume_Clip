"""Offline tests: matcher rules, executor safety checks, and safe re-runs. No network.

    python -m pytest tests -q      (or: python tests/test_pipeline.py)
"""
import copy
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import executor  # noqa: E402
from match import Matcher  # noqa: E402
from state import State  # noqa: E402

BH, OTHER = "001BH", "001OTHER"


def acc(aid, name, street, city="Tiffin", parent=OTHER, rev=0, ar=0, **kw):
    a = {"account_id": aid, "name": name, "parent_id": parent, "parent_name": "", "billing_street": street,
         "billing_city": city, "billing_state": "OH", "billing_zip": "44883", "care_type": "Skilled Nursing",
         "status": "Active", "phone": "(111) 111-1111", "lifetime_revenue": rev, "outstanding_ar": ar,
         "chow_current_account": "", "duplicate_of_account": "", "note": ""}
    a.update(kw)
    return a


PARENTS = [acc(BH, "Bellhaven Senior Living (Parent Account)", "", parent=""),
           acc(OTHER, "Cedar Trail Communities (Parent Account)", "", parent="")]


def loc(name="Bellhaven of Tiffin", street="45 St Lawrence Dr", city="Tiffin", slug="/communities/x", care=None):
    return {"slug": slug, "url": "http://site" + slug, "name": name, "street": street, "city": city, "state": "OH",
            "zip": "44883", "care_offerings": care or ["Short-Term Rehabilitation & Nursing"], "administrator": "Pat Doe",
            "phone": "(111) 111-1111", "found_via": "directory", "parse_ok": True}


class FakeCRM:
    def __init__(self, accounts, contacts=()):
        self.accounts = {a["account_id"]: copy.deepcopy(a) for a in accounts}
        self.contacts = {c["contact_id"]: dict(c) for c in contacts}
        self.n = 0

    def get_account(self, aid):
        return copy.deepcopy(self.accounts[aid])

    def update_account(self, aid, fields):
        self.accounts[aid].update(fields)

    def create_account(self, fields):
        self.n += 1
        aid = f"001NEW{self.n}"
        self.accounts[aid] = {**acc(aid, "", ""), **fields}
        return aid

    def _request(self, method, path, json=None):
        self.contacts[path.rsplit("/", 1)[1]].update(json)


def run_matcher(accounts, locations, contacts=()):
    return Matcher(locations, accounts, list(contacts), BH).run()[0]


def tmp_state():
    return State(Path(tempfile.mkdtemp()) / "state.db")


def test_reparent_when_no_billing_hold():
    a = acc("001A", "Bellhaven of Tiffin", "45 St Lawrence Drive", rev=84000, ar=0)
    props = run_matcher(PARENTS + [a], [loc()])
    assert [p["kind"] for p in props] == ["reparent"]
    assert props[0]["steps"][0]["fields"] == {"parent_id": BH}


def test_chow_when_revenue_and_ar():
    a = acc("001A", "Bellhaven of Tiffin", "45 St Lawrence Dr", rev=84000, ar=12400)
    props = run_matcher(PARENTS + [a], [loc()])
    assert [p["kind"] for p in props] == ["chow"]
    crm, st = FakeCRM(PARENTS + [a]), tmp_state()
    st.sync_proposals(st.start_run(), props)
    executor.apply(st, crm, props[0]["id"])
    old = crm.accounts["001A"]
    new_id = old["chow_current_account"]
    assert old["parent_id"] == OTHER, "old account must keep its parent"
    assert {k: v for k, v in old.items() if k != "chow_current_account"} == \
           {k: v for k, v in a.items() if k != "chow_current_account"}, "old account otherwise untouched"
    assert crm.accounts[new_id]["parent_id"] == BH


def test_sop_guard_blocks_reparent_if_ar_appears_later():
    a = acc("001A", "Bellhaven of Tiffin", "45 St Lawrence Dr", rev=84000, ar=0)
    props = run_matcher(PARENTS + [a], [loc()])
    crm, st = FakeCRM(PARENTS + [a]), tmp_state()
    st.sync_proposals(st.start_run(), props)
    crm.accounts["001A"]["outstanding_ar"] = 500  # billing changed after the run
    try:
        executor.apply(st, crm, props[0]["id"])
        raise AssertionError("should have refused")
    except executor.StaleProposal:
        pass
    assert crm.accounts["001A"]["parent_id"] == OTHER


def test_duplicates_and_contact_move():
    keep = acc("001K", "Bellhaven of Tiffin", "45 St Lawrence Dr", parent=BH)
    dup = acc("001D", "Tiffin Care", "45 St Lawrence Drive", phone="(999) 999-9999")
    contact = {"contact_id": "003C", "account_id": "001D", "name": "Sam", "title": "DON", "is_active": True}
    props = run_matcher(PARENTS + [keep, dup], [loc()], [contact])
    assert [p["kind"] for p in props] == ["duplicate"]
    crm, st = FakeCRM(PARENTS + [keep, dup], [contact]), tmp_state()
    st.sync_proposals(st.start_run(), props)
    executor.apply(st, crm, props[0]["id"])
    assert crm.accounts["001D"]["status"] == "Inactive" and crm.accounts["001D"]["duplicate_of_account"] == "001K"
    assert crm.contacts["003C"]["account_id"] == "001K"


def test_name_alone_never_matches_and_create_is_proposed():
    other_city = acc("001X", "Amberly Manor", "918 S Nevada Ave", city="Colorado Springs")
    props = run_matcher(PARENTS + [other_city], [loc(name="Amberly Manor", street="4390 Darrow Rd", city="Hudson")])
    assert [p["kind"] for p in props] == ["create"]


def test_care_type_correct_value_is_kept_and_note_added():
    a = acc("001A", "Bellhaven of Tiffin", "45 St Lawrence Dr", parent=BH, care_type="Assisted Living")
    props = run_matcher(PARENTS + [a], [loc(care=["Assisted Living", "Memory Support"])])
    fields = props[0]["steps"][0]["fields"]
    assert "care_type" not in fields and "Assisted Living; Memory Support" in fields["note"]


def test_care_type_replaced_when_wrong_using_highest_level():
    a = acc("001A", "Bellhaven of Tiffin", "45 St Lawrence Dr", parent=BH, care_type="Independent Living")
    props = run_matcher(PARENTS + [a], [loc(care=["Assisted Living", "Memory Support"])])
    assert props[0]["steps"][0]["fields"]["care_type"] == "Memory Care"


def test_care_type_nothing_to_do_when_correct_and_noted():
    a = acc("001A", "Bellhaven of Tiffin", "45 St Lawrence Dr", parent=BH, care_type="Memory Care",
            note="Website care offerings: Assisted Living; Memory Support")
    assert run_matcher(PARENTS + [a], [loc(care=["Assisted Living", "Memory Support"])]) == []


def test_not_on_site_only_when_scrape_complete():
    gone = acc("001G", "Bellhaven of Coldwater", "90 N Michigan Ave", city="Coldwater", parent=BH)
    assert [p["kind"] for p in run_matcher(PARENTS + [gone], [loc()])] == ["create", "not_on_site"]
    props = Matcher([loc()], PARENTS + [gone], [], BH, scrape_complete=False).run()[0]
    assert [p["kind"] for p in props] == ["create"]


def test_stale_proposal_is_not_written():
    a = acc("001A", "Old Name", "45 St Lawrence Dr", parent=BH)
    props = run_matcher(PARENTS + [a], [loc()])
    crm, st = FakeCRM(PARENTS + [a]), tmp_state()
    st.sync_proposals(st.start_run(), props)
    crm.accounts["001A"]["name"] = "Someone Renamed It"
    try:
        executor.apply(st, crm, props[0]["id"])
        raise AssertionError("should be stale")
    except executor.StaleProposal:
        pass
    assert crm.accounts["001A"]["name"] == "Someone Renamed It"


def test_rerun_is_safe():
    a = acc("001A", "Old Name", "45 St Lawrence Dr", parent=BH)
    b = acc("001B", "Bellhaven of Coldwater", "90 N Michigan Ave", city="Coldwater", parent=BH)
    crm, st = FakeCRM(PARENTS + [a, b]), tmp_state()
    props = run_matcher(list(crm.accounts.values()), [loc()])
    first = st.sync_proposals(st.start_run(), props)
    assert first["new"] == 2
    rename = next(p for p in props if p["kind"] == "rename")
    gone = next(p for p in props if p["kind"] == "not_on_site")
    executor.apply(st, crm, rename["id"]); st.set_status(rename["id"], "applied")
    st.set_status(gone["id"], "rejected")

    # Second run on the updated CRM: the rename is no longer needed, the rejection is remembered.
    props2 = run_matcher(list(crm.accounts.values()), [loc()])
    second = st.sync_proposals(st.start_run(), props2)
    assert second == {"new": 0, "refreshed": 0, "already_decided": 1, "obsolete": 0}
    assert st.counts() == {"applied": 1, "rejected": 1}


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
