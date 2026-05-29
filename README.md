# TriggerScout

**A miniature, working version of OpenFunnel's real-time GTM intelligence engine.**

TriggerScout ingests raw sales signals (job postings, funding announcements, social posts), runs them through a compound Claude agent, and outputs ranked, scored leads with outreach drafts — ready to drop into a CRM.

---

## Why this maps to OpenFunnel

OpenFunnel is building a real-time GTM intelligence layer that surfaces buying signals and turns them into pipeline.  TriggerScout is the same core loop in ~1,500 lines of Python: trigger definition → signal ingestion → compound LLM agent (extract → match → score → act) → ranked CRM-ready output.  It demonstrates the architectural intuition behind the product — async pipelines, trigger compilers, structured LLM outputs, content-hash dedup — not just the ability to call an API.

---

## 60-second quickstart

```bash
# 1. Clone and install
git clone https://github.com/kush-rm/TriggerScout-Prototype---OpenFunnel.git
cd TriggerScout-Prototype---OpenFunnel
make install
source .venv/bin/activate

# 2. Add your Anthropic key
cp .env.example .env
# edit .env: set ANTHROPIC_API_KEY=sk-ant-...

# 3. Run the demo (sample data, no live API calls to external sources)
make demo

# 4. Open the dashboard
make dashboard
```

`make demo` processes 10 signals from the built-in dataset and prints a ranked table.  `make dashboard` opens the Streamlit UI to browse results with full reasoning and outreach drafts.

---

## Example output

```
┌─────────────────────────────────────────────────────────────────────────────┐
│  TriggerScout  run a1b2c3d4                                                 │
│  Signals ingested: 10 │ Processed: 10 │ Cache hits: 0                      │
│  Tokens: 24,130       │ Est. cost: $0.0421 │ Wall time: 18.3s               │
│  p50 latency: 1,820ms │ p95 latency: 3,140ms                                │
├─────────────────────────────────────────────────────────────────────────────┤
│ #  Company             Event            Score   Bucket  Action              │
├─────────────────────────────────────────────────────────────────────────────┤
│ 1  Halo SaaS           social_post        92     HOT    LinkedIn outreach   │
│ 2  Velox Payments      job_posting        89     HOT    Send intro email    │
│ 3  Sprout Marketplace  social_post        87     HOT    Call today          │
│ 4  Bloom MarTech       funding            61     WARM   Add to sequence     │
│ 5  Flowstate           funding            52     WARM   Monitor & revisit   │
...
```

CRM-ready JSONL is written to `results/scored_signals.jsonl`.

---

## What I'd build next with more time

1. **More live sources** — LinkedIn job postings via Apify, Crunchbase funding webhooks, G2 review scraper.
2. **Confidence calibration eval** — track not just bucket accuracy but whether model confidence scores are well-calibrated.
3. **CRM integrations** — push hot signals directly to HubSpot/Salesforce sequences via their APIs.
4. **Webhook ingest server** — FastAPI endpoint so external tools can POST signals in real-time instead of batch.
5. **Signal deduplication across sources** — same company raising a round might appear in TechCrunch, LinkedIn, and HN simultaneously; merge them.
6. **Fine-tuning / prompt caching** — for high-volume deployments, cache the system prompt and ICP context across calls to reduce cost by ~80%.
7. **Feedback loop** — let sales reps mark outcomes (booked / ignored) and use those labels to improve scoring calibration.

---

## Project structure

```
trigger-scout/
├── config/           # ICP + trigger definitions (YAML)
├── data/             # 30-signal seeded offline dataset
├── src/triggerscout/
│   ├── agent/        # Compound agent: extract → match → score → act
│   ├── sources/      # Pluggable signal sources (sample + HN live)
│   ├── store.py      # SQLite persistence + dedup
│   ├── observability.py
│   └── cli.py
├── dashboard/app.py  # Streamlit UI
├── eval/             # 15 labeled signals + eval script
└── tests/            # 41 tests, all mocked (no live API)
```

## Commands

| Command | Description |
|---|---|
| `make install` | Create venv and install all deps |
| `make demo` | Run pipeline on 10 sample signals |
| `make dashboard` | Launch Streamlit dashboard |
| `make eval` | Run eval harness on 15 labeled signals |
| `make test` | Run test suite (no live API calls) |
| `make lint` | Run ruff linter |
| `triggerscout run --source hn --limit 20` | Process live HN hiring signals |

## Requirements

- Python 3.11+
- Anthropic API key (Claude claude-sonnet-4-6)
