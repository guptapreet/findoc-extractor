# FinDoc Extractor

Upload an invoice, receipt or bank statement (PDF, PNG or JPG) and get validated, structured JSON back. Fields the system isn't sure about go to a person, and every correction is recorded.

> Status (2026-12-27): working end to end, and measured with the real model on 50 synthetic documents. Prepared for a public demo, but **not deployed**. Not tried on real documents.

## The problem
Typing invoices into accounting software is slow. A vision model can read them, but it is sometimes wrong and it doesn't say so. In finance, a wrong total that looks right is worse than no total.

So this project uses the model only for reading. Ordinary code then checks what financial documents let you check: line items add up, the GSTIN checksum is right, each bank balance follows from the row above. When a check fails, a person looks.

## How it works
```mermaid
flowchart LR
    U[PDF / PNG / JPG] --> G[Upload limit<br/>per client]
    G --> L[Separate process:<br/>check type, size, pages<br/>turn into page images]
    L --> M[Gemini, daily cap<br/>copies text as printed]
    M --> I[Convert text to<br/>paise and dates]
    I --> V[Validators<br/>sums, GSTIN, GST split, balances]
    V --> C{Every field<br/>confident enough?}
    C -- yes --> A[(SQLite<br/>auto approved)]
    C -- no --> R[Review page]
    R -- correct / approve / reject --> D[(SQLite<br/>+ audit trail)]
    R -. corrections are checked again .-> I
```

| File | Job |
|---|---|
| `app/main.py` | HTTP routes, the review page, error messages |
| `app/web.py` | Around every request: visitor cookie, request id, log line, security headers, body size |
| `app/limits.py` | Who is calling, and how often they may upload |
| `app/documents.py` | Checks the file and starts the worker below |
| `app/render_worker.py` | A separate process that turns the file into PNG pages |
| `app/llm.py` | The only file that knows about Gemini: prompt, timeout, retry |
| `app/schemas.py` | Data shapes: as printed (text) and typed (paise, dates) |
| `app/interpret.py` | Text to typed values, and back |
| `app/validators.py` | The business rules |
| `app/confidence.py` | A score per field, and the decision to review |
| `app/store.py` | SQLite: documents, audit trail, daily model calls, deletion |
| `app/export.py` | CSV download |
| `app/logs.py` | JSON log lines without personal data |
| `app/config.py` | All settings and limits |
| `evals/` | Synthetic documents, scoring, eval runner |

## Design decisions
| Decision | Options considered | Choice & why |
|---|---|---|
| What the model returns | Final typed values, or text as printed | **Text as printed.** The model copies `"1,23,456.50"`; code turns it into 12345650 paise. Parsing in code can be tested, and a bad value becomes "unreadable" rather than a guess. |
| Money | Float, decimal, integer | **Integer paise**, as in Project 1. No rounding surprises. |
| PDF and images | Send the PDF as is, extract its text, or render pages | **Render every page to an image.** One path for PDFs, scans and photos, and page and pixel limits are easy to enforce. Cost: we ignore the exact text a digital PDF already contains. |
| Wrong sums | Ask the model again, or ask a person | **Ask a person.** Telling a model "the total doesn't add up" invites it to invent a total that does. The prompt also says to copy mistakes as printed. |
| Confidence | Model's own percentage, token probabilities, or rules | **Rules first, then the model's list of unsure fields.** Scores are hand-picked ranks (failed check 0.20, unsure 0.50, untestable 0.85, passed a check 0.95), not probabilities. The review threshold is 0.80. |
| Database | PostgreSQL (the original plan), SQLite | **SQLite.** Nothing to install, and enough for one small server. It is plain SQL in one file (`store.py`). Move to Postgres when several servers or many writers need it. |
| Review flow | Edit JSON, or a form next to the document | **A form beside the original.** Corrections go through the same parsing and rules as the model's answer. The save only works if the document is still waiting, so two reviewers can't overwrite each other. |
| Paper that is itself wrong | Block approval, or allow it | **Allow it.** The reviewer confirms what the page says; the failed check stays on the record. |
| Slow model calls | Background queue, or wait | **Wait inside the request.** Simple. At most 3 uploads run at once and the next one gets "busy, try again". A queue comes first if volume grows. |
| Retry | SDK default, or our own | **Our own small loop:** only 429 and 503, with growing delays, and no new attempt after 45 s in total. A timeout isn't retried, because the user already waited 45 s. A used-up daily quota isn't retried either. |
| Hostile files | Check inside the server, or in another process | **Another process**, with 30 s, 400 MB (on Linux) and no API key. If a PDF hangs or crashes the reader, only that process ends. Cost: about a quarter of a second per upload. |
| Showing the original | Serve the uploaded file, or our own page images | **Our own images.** Opening a stranger's PDF in the browser is a risk. The fresh PNG has no scripts and no photo location, and it is exactly what the model saw. |
| Who owns a document | Accounts, or a random cookie | **A random cookie.** Nobody makes an account to try a demo. Clear the cookie and the documents are out of reach. |
| Fake model | A setting, or test code only | **Test code only** (`tests/fake_llm.py`). No setting can turn it on in the real server or the eval. |

## Run it
Needs Python 3.10 or newer.
```bash
cd 02-findoc-extractor
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```
Create a free Gemini key at aistudio.google.com/apikey and put it in a new file `02-findoc-extractor/.env` (git-ignored):
```
GEMINI_API_KEY=your-key
```
Settings come from this file, or from environment variables that start with `FINDOC_`, such as `FINDOC_GEMINI_API_KEY`. A plain `GEMINI_API_KEY` in your shell is ignored, so another project's key is never used by accident.

| Setting | Default | Meaning |
|---|---|---|
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | |
| `MODEL_CALLS_PER_DAY` | 100 | Everyone together, retries included, per UTC day. `0` switches the model off |
| `UPLOADS_PER_HOUR` | 10 | Per client address |
| `RETENTION_HOURS` | 24 | Uploads are deleted after this |
| `HTTPS` | off | `1` when the site is served over https |
| `PROXY_HOPS` | 0 | How many proxies stand in front of the app |
| `DATA_DIR` | `data/` | Database and page images |

```bash
.venv/bin/uvicorn app.main:create_app --factory --port 3010   # http://localhost:3010
.venv/bin/python -m pytest                                    # no key needed
.venv/bin/ruff check .
.venv/bin/uvicorn tests.fake_server:create_fake_app --factory --port 3010   # click through the pages without a key
```
On Gemini's free tier, Google may use what you send to improve its products. Upload only synthetic documents.

The API: `POST /documents` (form field `file`), then `GET` or `DELETE /documents/{id}`, and `GET /documents/{id}/export.csv`. Keep the `visitor` cookie from the first answer, or you can't reach your document again. `GET /healthz` is for the host.

## What protects a public copy
| Risk | Protection |
|---|---|
| One visitor sees another's documents | Every read, change, export and delete checks the visitor cookie. Someone else's document answers 404, as if it didn't exist |
| Documents stay on the server | Deleted after 24 hours, or at once with a button. Expired documents are hidden even before the clean-up runs |
| Huge or hostile files | The body is cut off at 10 MB while it arrives; the type comes from the content, not the name; 5 pages, 25 million pixels; opened in a separate process |
| Someone uses up the model quota | 10 uploads an hour per client address, and a daily cap for everyone that also counts retries |
| Scripts in a file name or document | Values are escaped, inline scripts are blocked, and the CSV can't contain formulas |
| Another website acts for a visitor | Requests that a browser marks as coming from another site are refused |
| Personal data in logs | Only ids, statuses and timings. For an error: its type and place in the code, never its message |

## Put it online
Not done yet. This guide is for **Render**, whose free plan gives 512 MB of memory. The Docker image has not been built on the laptop this was written on (no Docker there); the CI workflow builds and starts it.

**Only Preet can do these**, because they need Preet's accounts and key:
1. **Make a separate GitHub repo.** Don't publish the whole portfolio folder: it holds the job tracker and applications.
   ```bash
   mkdir ~/Documents/findoc-extractor
   rsync -a --exclude .venv --exclude data --exclude __pycache__ --exclude .pytest_cache --exclude .ruff_cache --exclude '.env*' ~/Documents/ai-engineer-portfolio/02-findoc-extractor/ ~/Documents/findoc-extractor/
   cd ~/Documents/findoc-extractor && git init -b main && git add . && git status   # check that no .env is listed
   git commit -m "FinDoc Extractor"
   ```
   Create an empty repo on GitHub and push to it.
2. Wait until both jobs under the repo's **Actions** tab are green. The workflow works as it is, because it is now at the top of the repo.
3. Create a **separate Gemini key in a new Google project** for the demo, without billing. Quotas are per project, so visitors can't use up the quota of the other projects, and there is nothing to pay. Look up its daily limit at aistudio.google.com/rate-limit.
4. Sign up at render.com (I could not confirm whether it asks for a payment card), then **New → Web Service** and pick the repository:

| Field | Value |
|---|---|
| Language | Docker |
| Instance type | Free |
| Health check path (Advanced) | `/healthz` |
| `FINDOC_GEMINI_API_KEY` | the new key |
| `FINDOC_HTTPS` | `1` |
| `FINDOC_PROXY_HOPS` | `1` |
| `FINDOC_MODEL_CALLS_PER_DAY` | about half of the daily limit from step 3 |

5. Check it from outside. This makes no model calls, but uses up your own uploads for an hour:
```bash
.venv/bin/python -m scripts.check_deploy https://your-app.onrender.com
```
6. Then try one upload from a phone on mobile data. It should work. If it says "too many uploads", all visitors look like one address: raise `FINDOC_PROXY_HOPS` by 1 and repeat steps 5 and 6. If the check about made-up addresses fails, the number is too high.
7. Try one sample, then change the status line at the top of this file.

**To switch the model off in a hurry,** set `FINDOC_MODEL_CALLS_PER_DAY` to `0`: the site stays up and says today's calls are used up.

What the free plan means: the server sleeps after 15 minutes without visitors, the next visitor waits about a minute, and everything on its disk is lost when it sleeps. Lost documents are fine here. But the daily count of model calls starts again too, so Google's own limit on the free key is the real last stop.

## Eval
50 synthetic documents (20 invoices, 15 receipts, 15 statements) in 7 layouts. 14 are noisy "scans", 10 contain a deliberate mistake such as a wrong total, and 20 are held out: don't look at their errors while changing the prompt. Names are made up, and every GSTIN contains the PAN number 0000, which is never issued.

```bash
.venv/bin/python -m evals.generate            # rebuilds the same 50 files
.venv/bin/python -m evals.run --split dev     # while working on the prompt
.venv/bin/python -m evals.run                 # all 50, for the table below (needs the key)
```

### Results
`gemini-3.5-flash-lite`, all 50 documents, 2026-12-24, one run. The prompt was not changed after seeing any result.

| Metric | Value |
|---|---|
| Documents completed | 50 of 50 |
| Field accuracy | 99.6% (443 of 445) |
| Field accuracy, held-out documents | 100% (173 of 173, 20 documents) |
| Field accuracy, noisy documents | 100% (126 of 126) |
| Table cell accuracy (line items, transactions) | 99.9% (1451 of 1452) |
| Documents sent to review | 11 of 50 (22%) |
| Inconsistent documents caught | 10 of 10 |
| Consistent documents sent to review | 1 of 40, and it did contain a misread value |
| Wrong values not flagged | 2 |
| Latency per document | median 5.5 s, p95 20 s |
| Tokens per document | 2,131 on average |

**The three mistakes**, all in bank statements from the dev split:
- A misread balance. The running-balance check caught it and sent the document to review.
- An account number read with nine leading zeros instead of eight. **Not flagged, and the document was approved automatically.** It happened in every run.
- A misread account holder name. Not flagged as a field, but the document was in review for another reason. An earlier run read it correctly, so results vary a little between runs.

An earlier run of the 30 dev documents finished only 24, because calls timed out, partly while the laptop slept. The eval now retries timeouts; the web app still doesn't.

After this run the page images moved to a separate process, and amounts and quantities too large to be real are now refused. For all 50 documents the images sent to the model and the results of the rules are byte for byte the same as before, and the prompt is unchanged, so the accuracy above still applies. Latency grows by about a quarter of a second. The eval was not run again.

Fields that are empty in both the label and the answer are not counted, because they would inflate the accuracy. Latency includes any retry waits. Failed calls are reported as documents not completed.

## Limits
- The documents are synthetic, clean in structure and written by the builder. The score will show regressions, not real-world accuracy.
- **Errors no rule covers can slip through:** a misread name, account number, invoice number or description passes unless the model says it was unsure. The eval counts these as "wrong values not flagged".
- The GST state check compares the two GSTINs. Real invoices can differ because of the place of supply; those go to review.
- No accounts. A visitor is a cookie, and reviewers type any name they like, so the audit trail shows what changed but doesn't prove who did it.
- Page images and extracted values are stored unencrypted in `data/` until they are deleted.
- The upload limit is kept in memory: a restart clears it, and it only works with one server process.
- Someone with many addresses can use up the daily cap, and the demo is then closed until midnight UTC. That costs no money, only availability.
- On Render's free plan memory is tight: one 25-megapixel image needs about 330 MB in the worker (measured on macOS), next to the server itself.
- The automatic deletion also removes the audit trail. Right for a demo, wrong for real accounting, where records must be kept.
