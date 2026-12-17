# Take-Home Assessment — Bellhaven Ownership Sync

## Why this exercise

One of the toughest parts of keeping our CRM clean is that long term care facilities are constantly being bought and sold. Roughly sixty percent of the LTC facilities we work with are owned by a larger parent company, and ownership changes hands all the time. Facilities get acquired, rebranded, split up, and consolidated, and every one of those events can quietly break the link between a facility and its parent company in our CRM.

Those links matter a lot. Selling to a corporate owned facility works differently than selling to an independent one. Contracts often need corporate sign off, and outreach frequently has to go through the corporate office rather than the facility itself. So knowing which parent company owns a given facility at any given moment is core to how our sales team operates, and keeping that ownership picture accurate is an ongoing, real problem for our team.

This exercise is a scaled down version of a system we actually run in production. We built a fictional operator so you can work with realistic, messy data without touching our real CRM.

## The scenario

Bellhaven Senior Living is a senior care operator (fictional, built for this exercise). Their communities are listed on their website. You have API access to our CRM sandbox, which contains around 120 accounts of varying quality. Like any real CRM, some of the data is stale, duplicated, or mislabeled.

- **Website** · https://analyst-assessment-production.up.railway.app
- **CRM API base** · https://analyst-assessment-production.up.railway.app/api/v1
- **Interactive API docs** · https://analyst-assessment-production.up.railway.app/api/docs
- **CRM browser (read only)** · click around your copy of the CRM the way a sales rep would. All changes still go through the API.

**Your personal API token (send it on every request)**

```
<your-token>
```

```bash
curl -H "Authorization: Bearer <your-token>" \
  "https://analyst-assessment-production.up.railway.app/api/v1/accounts?q=bellhaven"
```

Your token maps to your own isolated copy of the CRM. You can't break anything, so explore freely.

## What to build

1. **A scraper** that pulls every Bellhaven location from the website (name, address, city, state, zip, care offerings).
2. **Matching logic** that links each location to the right CRM account and classifies it. Some possibilities you should handle include:
   - a confident match,
   - a match that needs a fix (for example a wrong parent account or an outdated name),
   - a location that has no CRM account yet,
   - CRM accounts under the Bellhaven parent that no longer appear on the website.
3. **A small review app** (running locally is fine) where a reviewer sees each proposed change with its supporting evidence and can approve or reject it. Approved changes write back to the CRM through the API. Nothing writes without approval.
4. **Built to run daily.** Include the schedule configuration you would use (a cron entry or a GitHub Actions workflow file is fine, it does not need to be live). Re-runs must be safe. Running the pipeline a second time must not re-propose items that were already decided.

### Useful CRM conventions

- Accounts have a `parent_id` linking facilities to their parent company account.
- Some of your findings won't be simple field updates. For example, you may conclude an account is a duplicate or shouldn't be under Bellhaven anymore. Your tools for expressing those outcomes are the `status` field (valid values are `Active`, `Inactive`, and `Needs Review`) and the free text `note` field.
- There is no merge or delete in this API. If you conclude an account is a duplicate of another, set `duplicate_of_account` on the losing copy to the surviving account's id and mark it `Inactive`. Explain your choices in the writeup.

> **Important.** Your finished submission is a corrected CRM, not just a tool. Before the deadline, actually run your pipeline, review the proposals in your app, and approve the ones you believe are right so the changes land in your CRM copy. We evaluate the end state of your data alongside the system that produced it. A review queue full of unapproved proposals scores the same as doing nothing.

> **Record a short demo while you review.** When you work through your review queue, screen record about 2 minutes of it and talk us through what you're doing. Show a few proposals with their evidence, approve one, reject one, and then show the approved change landing in the CRM browser. Polish doesn't matter. Any free screen recorder works (Loom, an unlisted YouTube video, or a Google Drive file). Please set sharing to anyone with the link can view, and paste the link in the form below.

### SOP you must follow (CHOW)

Some facilities have billing history with us, and every account carries `lifetime_revenue` and `outstanding_ar` fields. When an account needs to move to a different parent, check them first.

- **If the account has revenue history AND outstanding AR > 0:** our billing team needs the old account preserved, so you must **NOT** change its parent. Instead, leave the existing account exactly as it is, create a new account for the facility under the correct parent, and set `chow_current_account` on the OLD account to the new account's id (CHOW stands for change of ownership).
- **If the account has no revenue history, or no outstanding AR:** re-parent the existing account directly.

Handling this correctly matters as much as the matching itself.

## Ground rules

- Use any AI tools you like. That is the point. We work this way daily and we want to see how well you direct these tools and check their work. Free chat tiers of Claude, ChatGPT, or Gemini are fully sufficient. You do not need any paid API keys. Your CRM token is the only key this exercise requires, and nothing in it requires LLM calls inside your pipeline itself. If you do want your pipeline to call an LLM, Gemini's API currently offers a free tier.
- Expect this to take roughly 2 focused hours. Note your actual time honestly below. A longer but perfect submission does not outscore a fast, sound one.
- Nothing needs to be hosted or deployed. You'll demo your app from your own machine in a live 45 minute walkthrough, which includes making a small live change to your system.
