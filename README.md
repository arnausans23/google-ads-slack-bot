# 🤖 Google Ads Slack Bot

**Ask your Google Ads data anything — in natural language, from Slack.**

A Slack bot that translates plain-language questions into GAQL queries, fans them out across a multi-MCC account tree in parallel, and returns formatted results — all inside a single Slack message that updates in real time.

Built for performance marketing teams managing large Google Ads setups (10+ MCCs, 200+ sub-accounts).

---

## How it works

```
You in Slack                          What happens under the hood
─────────────────────────────────     ──────────────────────────────────────

@ads-bot spend by MCC last week  →    1. Claude interprets the question
                                      2. Generates a structured GAQL query
                                      3. Fans it out to all sub-accounts
                                      4. Aggregates and formats results
                                      5. Updates the Slack message in real time
```

```
🔍 Analyzing: spend by MCC last week
✅ Query generated in 1.2s — grouped by MCC, sorted ↓
⏳ Querying 247 accounts on Google Ads...
```

```
🔍 spend by MCC last week

MCC          | Spend
─────────────┼───────────
MCC Delta    | 48,320.14€
MCC Gamma    | 31,744.09€
MCC Beta     | 27,102.55€
...

💰 Total: 189,441.33€

⏱ 34s total (plan 1.2s + query 32s) · 247/247 accounts with data
```

---

## Pipeline

```
   Slack message
        │
        ▼
  ┌─────────────┐     Claude receives a system prompt encoding
  │ claude_gaql  │     MCC names, GAQL syntax rules, date logic,
  │              │     and vertical classification. Returns a
  │  Claude API  │     structured QueryPlan — not a raw string.
  └──────┬──────┘
         │
         ▼
  ┌──────────────────┐
  │ google_ads_runner │     Discovers all sub-accounts at startup.
  │                  │     Filters by MCC / vertical / account name.
  │  Google Ads API  │     Executes GAQL in parallel via ThreadPool.
  └──────┬──────────┘
         │
         ▼
  ┌─────────────┐     Flattens protobuf rows, aggregates by MCC,
  │  formatter   │     applies computed columns (%, ratios),
  │              │     sorts, truncates, and renders an ASCII table.
  └──────┬──────┘
         │
         ▼
   Slack message update
```

### QueryPlan — the key abstraction

Instead of generating a raw GAQL string, Claude returns a structured execution plan:

```python
@dataclass
class QueryPlan:
    gaql: str                   # SELECT ... FROM ... WHERE ...
    filter_mcc: str             # "MCC Gamma" — which accounts to query
    filter_account_name: str    # "PT" — substring match on account name
    vertical: str               # "video" | "app" | "ecommerce" | "direct"
    group_by_mcc: bool          # roll up results per MCC
    sort_field: str             # e.g. "metrics.cost_micros"
    sort_order: str             # "asc" | "desc"
    result_limit: int           # max rows to display
    computed_columns: list      # post-query calculations
```

This means filtering, aggregation, sorting, and computed metrics are all handled in Python after the GAQL results come back — keeping queries simple and letting the pipeline do the heavy lifting.

---

## Features

| Feature | How it works |
|---|---|
| **Natural language queries** | Ask in any language — Claude interprets intent and generates valid GAQL |
| **Multi-MCC parallel execution** | Fans queries across all sub-accounts using ThreadPoolExecutor |
| **MCC filtering** | _"in delta"_ → queries only accounts under MCC Delta |
| **Account name filtering** | _"portugal"_ → filters accounts containing "PT" |
| **Vertical filtering** | _"video"_ or _"app"_ → filters by business vertical |
| **MCC-level aggregation** | _"by MCC"_ → results rolled up per MCC with totals |
| **Computed columns** | Percentage of total, ratios, spend-per-placement |
| **Real-time progress** | Single Slack message updates at each pipeline step |
| **Query queue** | Concurrent questions wait their turn — user gets notified |
| **CLI mode** | Full pipeline in terminal, no Slack needed |
| **Docker-ready** | Deploys to Render / Railway / Fly.io in minutes |

---

## Quick start

### Prerequisites

- Python 3.11+
- Google Ads API developer token (Standard access for cross-MCC)
- OAuth2 credentials for the top-level MCC
- Anthropic API key
- Slack app with Socket Mode enabled (`app_mentions:read`, `chat:write`, `im:history`, `im:read`)

### 1. Clone and install

```bash
git clone https://github.com/arnausans23/google-ads-slack-bot.git
cd google-ads-slack-bot
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
```

Edit `.env`:

```env
ANTHROPIC_API_KEY=sk-ant-...
```

Create `.slack.env`:

```env
SLACK_BOT_TOKEN=xoxb-...
SLACK_SIGNING_SECRET=...
SLACK_APP_TOKEN=xapp-...
```

### 3. Google Ads credentials

Create `google-ads.yaml`:

```yaml
developer_token: YOUR_DEVELOPER_TOKEN
client_id: YOUR_CLIENT_ID.apps.googleusercontent.com
client_secret: YOUR_CLIENT_SECRET
refresh_token: YOUR_REFRESH_TOKEN
login_customer_id: "1234567890"
use_proto_plus: true
```

### 4. MCC configuration

```bash
cp mccs.yaml.example mccs.yaml
```

Edit with your real MCC IDs and names:

```yaml
mccs:
  - id: "1234567890"
    name: "MCC Alpha"
  - id: "0987654321"
    name: "MCC Beta"
```

> After editing MCC names, also update the MCC list inside the system prompt in `claude_gaql.py` so Claude can resolve aliases correctly.

### 5. Run

```bash
python slack_ads_bot.py
```

```
INFO  MCCs configured: 3
INFO  Active accounts: 87
INFO  Slack bot started. Waiting for messages...
```

---

## Usage

### Slack — mention or DM the bot

```
@ads-bot spend by MCC last week
@ads-bot top 10 campaigns in Gamma last 30 days
@ads-bot portugal app spend in Beta this month
@ads-bot keywords with most conversions last 7 days
```

Filters stack — MCC + country + vertical all combine:

```
@ads-bot video france in Delta last week
→ filter_mcc: "MCC Delta", filter_account_name: "FR", vertical: "video"
→ segments.date BETWEEN '2026-05-18' AND '2026-05-24'
```

### CLI — no Slack needed

```bash
# Interactive mode
python conversational_agent.py

# Single question
python conversational_agent.py "top 5 campaigns by spend last 30 days"
```

---

## Project structure

```
google-ads-slack-bot/
│
├── slack_ads_bot.py          # Slack app — event handlers, query queue, real-time updates
├── claude_gaql.py            # Claude → structured QueryPlan (GAQL + filters + sort + computed cols)
├── google_ads_runner.py      # MCC loading, account discovery, parallel GAQL execution
├── formatter.py              # Table rendering, computed columns, MCC aggregation
├── conversational_agent.py   # CLI alternative — full pipeline without Slack
├── env_loader.py             # .env file loader
│
├── mccs.yaml.example         # MCC configuration template
├── google-ads.yaml           # Google Ads credentials (gitignored)
├── .env.example              # Environment variable template
├── requirements.txt
├── Dockerfile
└── docker-compose.yml
```

---

## Deployment

### Docker Compose

```bash
docker compose up -d
docker compose logs -f slack-bot
```

### Render / Railway / Fly.io

The bot auto-generates `google-ads.yaml` and `mccs.yaml` from environment variables at startup — no file mounts needed. Set:

```
ANTHROPIC_API_KEY
SLACK_BOT_TOKEN
SLACK_SIGNING_SECRET
SLACK_APP_TOKEN
GOOGLE_ADS_DEVELOPER_TOKEN
GOOGLE_ADS_CLIENT_ID
GOOGLE_ADS_CLIENT_SECRET
GOOGLE_ADS_REFRESH_TOKEN
GOOGLE_ADS_LOGIN_CUSTOMER_ID
MCCS_YAML                      # full contents of mccs.yaml as a single string
```

A health-check HTTP server starts on `$PORT` (default 10000) for platform liveness probes.

---

## Stack

**Python 3.12** · **Slack Bolt** (Socket Mode) · **Anthropic API** (Claude, tool use) · **Google Ads API** (GAQL, search_stream) · **ThreadPoolExecutor** (parallel execution) · **Docker**

---

## License

Shared as a portfolio project. Use freely as a reference or starting point.
