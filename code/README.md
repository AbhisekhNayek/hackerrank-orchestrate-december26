# CampaignIQ foundation

This phase loads campaign requests, looks up case scopes and dated client deliveries in read-only SQLite, and returns a schema-valid plan through `agent.plan_case`. The financial decision engine is a later phase. The current plans leave the budget unallocated. Use the commands below to validate the foundation with the supplied dataset.

## Setup and offline run

From the repository root with Python 3.11 or newer:

```console
python -m pip install -r code/requirements.txt
python -m unittest discover -s code -p "test_*.py" -v
python code/main.py plan --mode offline --requests dataset/sample_marketing_requests.csv --output .campaigniq-cache/sample-plans.csv --trace code/traces/sample.jsonl
```

Keep the output under `.campaigniq-cache/` until the decision engine is ready to produce a submission. Omit `--output` to write CSV to stdout. With `--case-id`, the same command runs one request. To check a CSV independently, run the evaluator from `code/`:

```console
python -m evaluation.main --requests ../dataset/sample_marketing_requests.csv --plans ../.campaigniq-cache/sample-plans.csv
```

The evaluator checks the CSV contract, coverage, duplicate placements and budget reconciliation. Evidence quality and allocation decisions will need separate checks once the financial engine is implemented.

## Gemini opt-in

Configuration comes from the process environment, with the repository-root `.env` as a local fallback. To use a different file, pass `--env-file PATH` before the subcommand. `code/.env.example` contains the supported settings. Set `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) locally to use the Gemini Developer API. Do not include the key in commands, source code or traces.

```console
python code/main.py smoke-gemini
python code/main.py plan --mode gemini --requests dataset/sample_marketing_requests.csv --trace code/traces/sample-gemini.jsonl
```

The first command sends one small structured-generation request with no dataset content. It bypasses caching and retrying. It exits `0` for a validated reply, `2` when a key or call budget is unavailable, and `1` for a failed request or an invalid reply. Gemini mode on `plan` uses model responses only to classify request intent in the trace, while Python produces the same deferred plan. The default is offline. Gemini mode uses the configured Gemini model and falls back locally on errors. Charges, if any, depend on the configured Gemini account and model. The application does not change accounts, providers, or models during a run.

| Setting | Default and behavior |
| --- | --- |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite`. |
| `CAMPAIGNIQ_MODE` | `offline`. Use `gemini` or `--mode gemini` to opt in to the provider. |
| `CAMPAIGNIQ_TIMEOUT_SECONDS` | `20` for each SDK request. |
| `CAMPAIGNIQ_MAX_ATTEMPTS` | `3` per generation, including the original call. |
| `CAMPAIGNIQ_MAX_API_CALLS` | `100` per CLI run, counting retries. Set `0` to allow cache reads without spending calls in Gemini mode with a configured key. |
| `CAMPAIGNIQ_BACKOFF_SECONDS`, `CAMPAIGNIQ_MAX_BACKOFF_SECONDS` | `1` and `16`. A `Retry-After` beyond this bound causes immediate fallback. |
| `CAMPAIGNIQ_CACHE_PATH` | `.campaigniq-cache/responses.sqlite`. Contains only validated structured outputs keyed by model, prompt, schema, and relevant inputs. |

The Gemini usage summary counts actual SDK invocations, validated cache hits, and calls for which usage metadata was returned. Token totals sum observed counts, with `null` for a token field that was never reported. A cache hit does not count as a new API call or inherit historical usage. Keep the cache and generated traces local. [Google Gen AI Python SDK](https://github.com/googleapis/python-genai)
