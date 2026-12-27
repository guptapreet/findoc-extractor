"""Runs the labelled documents through the real pipeline with the real model, and prints a report.

    .venv/bin/python -m evals.run                              all 50
    .venv/bin/python -m evals.run --split dev                  while changing the prompt
    .venv/bin/python -m evals.run invoice_01.pdf receipt_02.pdf

It always uses Gemini. There is no option for the fake adapter, so a report can't come from it.
"""
import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from app import config
from app.llm import ExtractorError, GeminiExtractor
from app.pipeline import process
from evals.generate import DATASET, generate
from evals.scoring import compare, summarize

RESULTS = Path(__file__).parent / "results"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("files", nargs="*", help="only these files")
    parser.add_argument("--split", choices=["dev", "heldout"])
    parser.add_argument("--gap", type=float, default=8, help="seconds between documents (free tier rate limit)")
    options = parser.parse_args()

    try:
        extractor = GeminiExtractor(attempts=5, first_delay_s=10, retry_timeouts=True)  # more patient than the web app
    except ExtractorError as error:
        raise SystemExit(f"{error}\nNothing was run.") from None

    if not (DATASET / "labels.json").exists():
        generate()
    labels = json.loads((DATASET / "labels.json").read_text())
    selected = [d for d in labels
                if (not options.files or d["file"] in options.files) and options.split in (None, d["split"])]
    if not selected:
        raise SystemExit("No documents match.")

    rows = []
    for index, label in enumerate(selected):
        if index:
            time.sleep(options.gap)
        row = {key: label[key] for key in ("file", "split", "layout", "noisy", "defect")}
        row["doc_type"] = label["document"]["doc_type"]
        try:
            result, _ = process((DATASET / label["file"]).read_bytes(), extractor)
            row.update(compare(label["document"], result), needs_review=result.needs_review, latency_ms=result.latency_ms,
                       input_tokens=result.input_tokens, output_tokens=result.output_tokens)
            print(f"{row['file']:24} fields {row['fields_ok']}/{row['fields']}  cells {row['cells_ok']}/{row['cells']}  "
                  f"{'review' if row['needs_review'] else 'auto  '}  {row['latency_ms']} ms  {', '.join(row['wrong'])}")
        except Exception as error:  # one bad document must not stop the run; it is counted in the report
            row["error"] = f"{type(error).__name__}: {error}"[:300]
            print(f"{row['file']:24} ERROR {row['error']}")
        rows.append(row)

    ran_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    partial = bool(options.files or options.split)
    summary = {"model": config.GEMINI_MODEL, "ran_at": ran_at, "partial": partial, **summarize(rows)}
    print("\n" + json.dumps(summary, indent=2))

    RESULTS.mkdir(exist_ok=True)
    file = RESULTS / f"{'partial-' if partial else ''}{ran_at.replace(':', '-')}.json"
    file.write_text(json.dumps({"summary": summary, "documents": rows}, indent=1))
    print(f"\nSaved {file}")


if __name__ == "__main__":
    main()
