# Bellhaven → CRM ownership sync

Keeps the CRM's picture of which facilities Bellhaven Senior Living owns in line with Bellhaven's website.
A daily pipeline scrapes the website, matches every community to CRM accounts, and queues each difference
as a proposal. A reviewer approves or rejects each one in a local web app. Only an approval writes to the CRM.

## Setup

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # macOS/Linux: .venv/bin/python
cp .env.example .env                                       # then put your API token in .env
```

## Run

```bash
python pipeline.py            # scrape + match + queue proposals (never writes to the CRM)
python pipeline.py --dry-run  # print what it would propose, leave the queue alone
python app.py                 # review app at http://127.0.0.1:5000
python tests/test_pipeline.py # offline tests, no network
```

The review app also has a **Run pipeline now** button.

## How it fits together

| File | Role |
|---|---|
| [scrape.py](scrape.py) | Crawls the directory (following "Next" links), the homepage and the About page; parses every community page. Flags count mismatches with what the site says. |
| [match.py](match.py) | Matches each location to CRM accounts and builds proposals with evidence. Read-only. |
| [normalize.py](normalize.py) | Address, phone and name normalization; care offering mapping and ranking. |
| [state.py](state.py) | SQLite store: proposals, decisions, runs, audit log. |
| [executor.py](executor.py) | The only code that writes to the CRM, and only for an approved proposal. |
| [app.py](app.py) + [templates/](templates/) | Review app: proposal queue, per-facility Summary, audit log. |
| [pipeline.py](pipeline.py) | Daily entry point. Saves a snapshot of every run's inputs in `data/snapshots/`. |
| [.github/workflows/daily-sync.yml](.github/workflows/daily-sync.yml), [schedule/crontab.txt](schedule/crontab.txt) | Schedule configuration. |
| [data/baseline_2026-12-16/](data/baseline_2026-12-16/) | Untouched copy of the CRM and website before any change. |

See [WRITEUP.md](WRITEUP.md) for the decisions and trade-offs.
