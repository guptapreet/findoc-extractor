"""Compares an extracted document with its label. Pure functions, no LLM."""
from itertools import zip_longest
from statistics import median
from typing import Any

from app.config import REVIEW_THRESHOLD
from app.schemas import Result


def same(expected: Any, actual: Any) -> bool:
    """Exact match, except that letter case and repeated spaces don't count."""
    if isinstance(expected, str) and isinstance(actual, str):
        return " ".join(expected.lower().split()) == " ".join(actual.lower().split())
    return expected == actual


def compare(expected: dict, result: Result) -> dict:
    """Both sides are the typed JSON (paise, ISO dates). A field that is empty on both sides is not
    counted: giving points for "correctly found nothing" would inflate the accuracy."""
    actual = result.document.model_dump(mode="json")
    fields = cells = fields_ok = cells_ok = 0
    wrong: list[str] = []
    missed: list[str] = []  # wrong, and the confidence score didn't notice

    def note_wrong(name: str, scored_as: str) -> None:
        wrong.append(name)
        confidence = result.confidence.get(scored_as)
        if confidence is None or confidence.score >= REVIEW_THRESHOLD:
            missed.append(name)

    for field in {**expected, **actual}:
        want, got = expected.get(field), actual.get(field)
        if isinstance(want, list) or isinstance(got, list):
            # Tables are compared row by row in order. A missing or extra row makes all its cells wrong.
            for number, (a, b) in enumerate(zip_longest(want or [], got or [], fillvalue={}), start=1):
                for column in {**a, **b}:
                    if a.get(column) is None and b.get(column) is None:
                        continue
                    cells += 1
                    if same(a.get(column), b.get(column)):
                        cells_ok += 1
                    else:
                        note_wrong(f"{field}[{number}].{column}", field)
        elif want is not None or got is not None:
            fields += 1
            if same(want, got):
                fields_ok += 1
            else:
                note_wrong(field, field)
    return {"fields": fields, "fields_ok": fields_ok, "cells": cells, "cells_ok": cells_ok,
            "wrong": wrong, "missed": missed}


def percent(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}% ({part}/{whole})" if whole else "n/a"


def summarize(rows: list[dict]) -> dict:
    """`rows` are the eval's per-document results. Failed calls are reported, not hidden in the accuracy."""
    done = [r for r in rows if not r.get("error")]
    total = lambda key, subset=done: sum(r[key] for r in subset)

    def accuracy(subset: list[dict]) -> str:
        return percent(total("fields_ok", subset), total("fields", subset))

    broken = [r for r in done if r["defect"]]
    clean = [r for r in done if not r["defect"]]
    latencies = sorted(r["latency_ms"] for r in done)
    return {
        "documents_completed": f"{len(done)}/{len(rows)}",
        "field_accuracy": accuracy(done),
        "field_accuracy_heldout": accuracy([r for r in done if r["split"] == "heldout"]),
        "field_accuracy_noisy": accuracy([r for r in done if r["noisy"]]),
        "field_accuracy_by_type": {t: accuracy([r for r in done if r["doc_type"] == t])
                                   for t in sorted({r["doc_type"] for r in done})},
        "table_cell_accuracy": percent(total("cells_ok"), total("cells")),
        "sent_to_review": percent(total("needs_review"), len(done)),
        "inconsistent_docs_caught": percent(total("needs_review", broken), len(broken)),
        "clean_docs_sent_to_review": percent(total("needs_review", clean), len(clean)),
        "wrong_values_not_flagged": sum(len(r["missed"]) for r in done),
        "median_latency_ms": round(median(latencies)) if latencies else None,
        "p95_latency_ms": latencies[max(0, -(-len(latencies) * 95 // 100) - 1)] if latencies else None,
        "avg_tokens_per_doc": round((total("input_tokens") + total("output_tokens")) / len(done)) if done else None,
    }
