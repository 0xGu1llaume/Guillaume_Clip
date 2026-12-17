# Writeup: Bellhaven ownership sync

**Time spent:** _TODO_ · **Demo video:** _TODO_

## What it does

1. **Scrape** every Bellhaven community: name, address, care offerings, administrator, phone.
2. **Match** each one to CRM accounts and classify the difference.
3. **Queue** each difference as a proposal with its evidence. Nothing is written yet.
4. **Review** in a local app: approve (writes, then reads back to verify) or reject.
5. **Repeat daily.** Decisions are remembered, so re-runs never re-propose them.

## What the data contained

| Finding | Accounts | Outcome |
|---|---|---|
| Community missing from the directory | Bellhaven Meadows of Findlay is linked only from a homepage notice (site says 35, directory lists 34) | Scraper collects links from every page and warns on count mismatches |
| Wrong parent, no billing hold | Lima (Harborview), Zanesville (Cedar Trail), Findlay (no parent), Kettering (Harborview) | Re-parent directly |
| Wrong parent, revenue and AR > 0 | Tiffin, Marietta (Cedar Trail) | CHOW: old account untouched, new account under Bellhaven, `chow_current_account` on the old one |
| Outdated names | Riverbend Manor → Chagrin Falls, Sunny Acres → Willow Creek, Chesterton Senior Commons, Cedar Trail of Zanesville, Kettering Care Centre, plus 4 wording fixes | Rename to the website's name |
| Bad address data | Ashtabula has a PO box, Portsmouth zip 45626 vs 45662 | Fix the field |
| Duplicates | Owosso ×2; stale Harborview/Cedar Trail copies at Erie, Port Clinton, Monroe (×2); Kettering ×3 | Loser marked Inactive + `duplicate_of_account`; its contacts move to the survivor |
| Not in the CRM | Batavia, Carlisle, Union Square, Amberly Manor (Hudson, OH) | Create under Bellhaven |
| Under Bellhaven, not on the website | Alliance, Coldwater | Needs Review + note |
| Sold | Sandusky: Millstone has an account at the same address; Sandusky has revenue and AR | CHOW link to the existing Millstone account (no new account) |
| Traps avoided | CRM "Amberly Manor" is in Colorado Springs under Juniper; "Union Square Senior Living" (Juniper) is in the same city as Bellhaven at Union Square | Name alone never matches; both shown as "checked and ruled out" evidence |

## Key decisions

**Matching key.** Normalized street (Rd = Road, NW = Northwest…) + state + city or zip. Within the same city,
a matching phone or the website's administrator being a contact on the account also counts, which catches
the PO-box account. A name never matches on its own: names are what changes in an acquisition, and the
CRM has same-name accounts in other states.

**Choosing the survivor** when several accounts share a location: already under Bellhaven, then the website's
administrator is a contact, then phone match, then active, then billing history, then name. When every
strong signal ties (Kettering: three accounts, no contacts, no revenue), the proposals are marked medium
confidence and say so.

**SOP (change of ownership).** Applied when the matcher builds the proposal, and enforced a second time by
the executor against live data: no write may change `parent_id` on an account with revenue history and
outstanding AR. If AR appears between the run and the approval, the write is refused.

**Sandusky.** The SOP says to create a new account for the new owner. Millstone already has one at the same
address, so creating another would make a duplicate. The old account is left as is and
`chow_current_account` points to the existing Millstone account.

**Not on the website → Needs Review, not Inactive.** Disappearing from Bellhaven's site means Bellhaven
stopped listing it, not that the facility closed, and we don't know the new owner. Inactive would remove
it from reps' view while it may still be a live customer under someone else.

**Duplicates.** There's no merge, so the losing copy is marked Inactive, points to the survivor, and gets a
note. Its contacts are moved to the survivor so nobody is stranded on a retired account. A duplicate with
outstanding AR would be flagged Needs Review instead of being inactivated (none in this data).

**Care type: don't overwrite a correct value.** `care_type` holds one value, but some communities list
several offerings. If the CRM value is one of the website's offerings, it isn't wrong, just incomplete:
it's kept and the full list goes in the note (Erie). It's only replaced when it's empty or contradicts
the website, and then it takes the highest level of care
(Skilled Nursing > Memory Care > Assisted Living > Independent Living), because that drives staffing.
I first proposed "always the highest level" and changed it after reviewing Findlay: overwriting a
correct value added churn without adding information. Findlay had already been set to Memory Care under
the first rule, which is also one of its offerings, so it was left as it is.

**Not proposed: phone numbers.** About 10 matched accounts have a different phone than the website. It's
shown as evidence but not proposed: it isn't an ownership question and would clutter the review queue.
Easy to turn on.

**Not proposed: Harborview and Cedar Trail parent accounts.** Bellhaven acquired Harborview, but its parent
account isn't a facility. Whether to retire it is a call for sales leadership.

## Safety and re-runs

- **Deterministic proposal ids** (finding type + account/location + target values). Approved and rejected
  ids are never queued again. An open proposal that a later run no longer produces (someone fixed the CRM)
  becomes *obsolete*.
- **Stale check before writing:** the executor re-reads each account and refuses if any field the proposal
  relied on has changed.
- **Partial progress is saved**, so if the create step of a CHOW succeeds and the link step fails, a retry
  doesn't create a second account.
- **Every write is read back and verified**, and logged in the audit log.
- **Incomplete scrape guard:** if the scrape looks incomplete (fewer communities than the site states, or a
  page that doesn't parse), "not on website" checks are skipped, so an outage can't flag every account.
- **Snapshots:** the raw inputs of every run are saved, and an untouched baseline from before any change is
  in `data/baseline_2026-12-16/`.

## What I'd do next in production

- State in a shared database, with the review app hosted behind SSO and the reviewer's name on each decision.
- A Slack digest after each run ("4 new proposals, 1 stale").
- Track the website's history per community, to detect renames and closures over time, not just today's
  differences.
- Use more evidence for "not on website" accounts (state licensing data, the new owner's website).
