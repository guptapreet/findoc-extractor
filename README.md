# FinDoc Extractor

Turns invoices, bank statements and receipts (PDF or image) into validated, structured JSON. Low-confidence fields go to a human review queue.

> Status: planned. Target is about 1.5 weeks.

## Goals
- **Strict schema** with Pydantic and field-level validation: totals add up, dates are valid, tax/GST checks pass.
- **Confidence scores**, with uncertain fields sent to a simple review UI.
- **Eval set:** about 50 labelled documents, measuring field-level accuracy before and after each prompt or model change.
- **Robustness:** retries, timeouts, large-file handling and PII masking in logs.

## Planned stack
Python · FastAPI · Pydantic · vision-capable LLM · PostgreSQL

## Design decisions (fill in as we build)
| Decision | Options considered | Choice & why |
|---|---|---|
| PDF/image preprocessing | | |
| Schema & validation rules | | |
| Confidence scoring | | |
| Review queue flow | | |

## Results (fill in from the eval script)
| Metric | Value |
|---|---|
| Field-level accuracy | |
| % docs needing review | |
| Median latency per doc | |
| Cost per doc | |
