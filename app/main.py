"""HTTP layer: upload, read, review, export, delete. Start with:
.venv/bin/uvicorn app.main:create_app --factory --port 3010
"""
import asyncio
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from threading import BoundedSemaphore

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import config
from app.confidence import label
from app.documents import BadUpload, detect_type
from app.export import to_csv
from app.interpret import to_raw
from app.limits import UploadLimiter, client_address
from app.llm import Extractor, ExtractorError, GeminiExtractor
from app.logs import request_id, setup_logging
from app.pipeline import evaluate, process
from app.schemas import RawExtraction, RawLineItem, RawTransaction, Result
from app.store import Change, Store
from app.web import add_guards

log = logging.getLogger(__name__)
HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals["confidence_label"] = label

TABLES = {"line_items": RawLineItem, "transactions": RawTransaction}
CLEANUP_EVERY_S = 600
MAX_CELL = 500  # characters in one box of the review form
SAMPLES = [  # synthetic, from evals/dataset
    {"file": "invoice_05.png", "title": "Clean invoice", "note": "Everything adds up"},
    {"file": "receipt_01.pdf", "title": "Receipt with a wrong total", "note": "Should be sent to review"},
    {"file": "bank_statement_05.jpg", "title": "Scanned bank statement", "note": "Noisy scan with running balances"},
]


def create_app(extractor: Extractor | None = None, data_dir: Path = config.DATA_DIR) -> FastAPI:
    """Tests pass in a fake extractor and a temporary folder. The real server passes nothing."""
    setup_logging()
    store = Store(data_dir, config.RETENTION_HOURS)
    limiter = UploadLimiter(config.UPLOADS_PER_HOUR)
    slots = BoundedSemaphore(config.UPLOADS_AT_ONCE)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """Code before `yield` runs at startup, code after it at shutdown."""
        cleanup = asyncio.create_task(delete_expired_forever(store))
        yield
        cleanup.cancel()

    # No /docs page: it loads scripts from another site, which our security headers forbid.
    app = FastAPI(title="FinDoc Extractor", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    add_guards(app, error_response)

    def spend_model_call() -> None:
        if not store.spend_model_call(config.MODEL_CALLS_PER_DAY):
            raise ExtractorError(503, "This demo has used all its model calls for today. Please try again tomorrow")

    def get_extractor() -> Extractor:
        nonlocal extractor  # like assigning to an outer `let` from inside a function
        if extractor is None:  # created on first use, so the server starts without a key
            if not config.GEMINI_API_KEY:
                log.error("GEMINI_API_KEY is missing")  # for the owner; a visitor can't do anything about it
                raise ExtractorError(503, "This server is not connected to a model yet")
            # A visitor is waiting: at most 45 s per call, and no new attempt after 45 s in total.
            extractor = GeminiExtractor(attempts=3, timeout_s=45, stop_retrying_after_s=45, before_call=spend_model_call)
        return extractor

    def find(request: Request, document_id: str) -> tuple[dict, Result]:
        row = store.get(document_id, request.state.visitor)
        if row is None:
            raise HTTPException(404, "No such document. It may have been deleted")
        return row, Result.model_validate_json(row["result_json"])

    # ---------- errors ----------

    @app.exception_handler(BadUpload)
    @app.exception_handler(ExtractorError)
    def explain(request: Request, error: BadUpload | ExtractorError) -> Response:
        log.warning("%s: %s", type(error).__name__, error)  # these messages are ours, they hold no document text
        return error_response(request, error.status, str(error))

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, error: StarletteHTTPException) -> Response:
        return error_response(request, error.status_code, error.detail, error.headers)

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, error: RequestValidationError) -> Response:
        fields = ", ".join(str(problem["loc"][-1]) for problem in error.errors())
        return error_response(request, 422, f"Missing or invalid: {fields}")

    # ---------- API ----------

    # Plain `def`, not `async def`: the model call blocks for seconds, and FastAPI runs plain
    # functions in a thread pool, so other requests keep moving.
    @app.post("/documents", status_code=201)
    def upload(request: Request, file: UploadFile) -> dict:
        wait = limiter.seconds_to_wait(client_address(request))
        if wait:
            raise HTTPException(429, f"Too many uploads. Please try again in {wait // 60 + 1} minutes",
                                headers={"Retry-After": str(wait)})
        if not slots.acquire(blocking=False):
            raise HTTPException(503, "The server is busy. Please try again in a moment", headers={"Retry-After": "15"})
        try:
            data = file.file.read(config.MAX_FILE_BYTES + 1)  # one byte over is enough to know it's too big
            result, pages = process(data, get_extractor())
            document_id = store.add(request.state.visitor, display_name(file.filename), detect_type(data), pages, result)
        finally:
            slots.release()
        log.info("document read", extra={"data": {
            "document": document_id, "doc_type": result.document.doc_type, "needs_review": result.needs_review,
            "read_ms": result.latency_ms, "tokens": result.input_tokens + result.output_tokens}})
        return {"id": document_id, **result.model_dump(mode="json")}

    @app.get("/documents/{document_id}")
    def read(request: Request, document_id: str) -> dict:
        row, result = find(request, document_id)
        return {"id": document_id, "status": row["status"], **result.model_dump(mode="json"),
                "audit": store.audit(document_id)}

    @app.delete("/documents/{document_id}", status_code=204)
    def delete(request: Request, document_id: str) -> None:
        find(request, document_id)
        store.delete(document_id)
        log.info("document deleted by its visitor", extra={"data": {"document": document_id}})

    @app.get("/documents/{document_id}/export.csv")
    def export_csv(request: Request, document_id: str) -> Response:
        row, result = find(request, document_id)
        # utf-8-sig adds a marker that Excel needs to show non-English letters correctly.
        return Response(to_csv(result, row["status"]).encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="findoc-{document_id[:8]}.csv"'})

    @app.get("/documents/{document_id}/pages/{number}")
    def page_image(request: Request, document_id: str, number: int) -> FileResponse:
        """The PNG we made, never the uploaded file: opening a stranger's PDF in the browser is a risk."""
        find(request, document_id)
        pages = store.pages(document_id)
        if not 1 <= number <= len(pages):
            raise HTTPException(404, "No such page")
        return FileResponse(pages[number - 1], media_type="image/png")

    @app.get("/healthz")
    def health() -> dict:
        """For the hosting platform. Never calls the model: that would spend quota on every check."""
        store.check()
        return {"status": "ok", "model_key": "set" if config.GEMINI_API_KEY else "missing"}

    # ---------- pages ----------

    @app.get("/", include_in_schema=False)
    def home(request: Request):
        return templates.TemplateResponse(request, "home.html", {
            "documents": store.list_documents(request.state.visitor), "samples": SAMPLES,
            "hours": config.RETENTION_HOURS, "max_pages": config.MAX_PAGES, "max_bytes": config.MAX_FILE_BYTES,
        })

    def review_page(request: Request, row: dict, result: Result, raw: RawExtraction, errors: list[str], status: int = 200):
        # Two empty rows, so a reviewer can add rows the model missed.
        editable = row["status"] == "needs_review"
        tables = {}
        for name, row_type in TABLES.items():
            if name in result.confidence:
                empty = {column: None for column in row_type.model_fields}
                tables[name] = [r.model_dump() for r in getattr(raw, name)] + ([empty, empty] if editable else [])
        return templates.TemplateResponse(request, "review.html", {
            "row": row, "result": result, "raw": raw, "tables": tables, "errors": errors, "editable": editable,
            "audit": store.audit(row["id"]), "threshold": config.REVIEW_THRESHOLD, "max_cell": MAX_CELL,
            "page_count": len(store.pages(row["id"])), "failed": [c for c in result.checks if not c.passed],
            "to_check": [f for f, c in result.confidence.items() if c.score < config.REVIEW_THRESHOLD],
        }, status_code=status)

    @app.get("/review/{document_id}", include_in_schema=False)
    def show_review(request: Request, document_id: str):
        row, result = find(request, document_id)
        return review_page(request, row, result, to_raw(result.document), errors=[])

    @app.post("/review/{document_id}", include_in_schema=False)
    def submit_review(request: Request, document_id: str, form: dict[str, str] = Depends(read_form)):
        row, before = find(request, document_id)
        if row["status"] != "needs_review":
            raise HTTPException(409, "This document has already been reviewed")
        reviewer = form.get("reviewer", "").strip()
        rejecting = form.get("action") == "reject"

        errors = []
        if rejecting:
            raw, after = to_raw(before.document), before
        else:
            raw = raw_from_form(before.document.doc_type, form)
            after = evaluate(raw, before.model)
            # Values we can't parse are refused. Rules that still fail are allowed: sometimes the paper
            # itself is wrong, and the reviewer's job is to confirm what it says.
            errors = [c.message for c in after.checks if c.name == "readable_value"]
        if not reviewer:
            errors.append("Please enter your name")
        if errors:
            return review_page(request, row, after, raw, errors, status=422)

        after = after.model_copy(update={"input_tokens": before.input_tokens, "output_tokens": before.output_tokens,
                                         "latency_ms": before.latency_ms})
        changes = differences(to_raw(before.document), to_raw(after.document))
        status = "rejected" if rejecting else "approved"
        if not store.finish_review(document_id, status, reviewer, after, changes):  # someone was a moment faster
            raise HTTPException(409, "This document has already been reviewed")
        log.info("document reviewed", extra={"data": {"document": document_id, "status": status,
                                                      "corrected": len(changes)}})
        return RedirectResponse(f"/review/{document_id}", status_code=303)  # 303: the browser follows with a GET

    return app


async def delete_expired_forever(store: Store) -> None:
    while True:
        try:
            deleted = await asyncio.to_thread(store.delete_expired)
            log.info("cleanup", extra={"data": {"deleted": deleted}})
        except Exception:  # try again next time; one failure must not end the clean-up for good
            log.exception("cleanup failed")
        await asyncio.sleep(CLEANUP_EVERY_S)


def error_response(request: Request, status: int, message: str, headers: dict | None = None) -> Response:
    """A page for people, JSON for scripts. The id lets the owner find the matching log lines."""
    if "text/html" in request.headers.get("accept", ""):
        return templates.TemplateResponse(request, "error.html", {"message": message, "request_id": request_id.get()},
                                          status_code=status, headers=headers)
    return JSONResponse({"detail": message, "request_id": request_id.get()}, status_code=status, headers=headers)


def display_name(filename: str | None) -> str:
    """Only ever shown on a page (escaped), never used as a path. Drops folders and invisible characters."""
    name = re.split(r"[/\\]", filename or "")[-1]
    return "".join(c for c in name if c.isprintable()).strip()[:100] or "unnamed"


async def read_form(request: Request) -> dict[str, str]:
    """The field names depend on the document type, so we read the form by hand. A 5-page statement can
    have a few hundred rows of 5 cells, more than the framework's default limit of 1000 fields."""
    form = {key: str(value) for key, value in (await request.form(max_files=0, max_fields=5000)).items()}
    if any(len(value) > MAX_CELL for value in form.values()):
        raise HTTPException(422, f"A value is longer than {MAX_CELL} characters")
    return form


def raw_from_form(doc_type: str, form: dict[str, str]) -> RawExtraction:
    """Form inputs are named `total` or `line_items.0.amount`. Rows left completely empty are dropped,
    which is also how a reviewer deletes a row."""
    raw: dict = {name: form.get(name) or None for name in RawExtraction.model_fields}
    raw.update(doc_type=doc_type, unsure_fields=[])
    for table, row_type in TABLES.items():
        numbers = sorted({int(m[1]) for key in form if (m := re.fullmatch(rf"{table}\.(\d{{1,4}})\.\w+", key))})
        rows = [{column: form.get(f"{table}.{n}.{column}") or None for column in row_type.model_fields} for n in numbers]
        raw[table] = [row for row in rows if any(row.values())]
    return RawExtraction.model_validate(raw)


def differences(before: RawExtraction, after: RawExtraction) -> list[Change]:
    old, new = flatten(before), flatten(after)
    return [(name, old.get(name, ""), new.get(name, ""))
            for name in {**old, **new} if old.get(name, "") != new.get(name, "")]


def flatten(raw: RawExtraction) -> dict[str, str]:
    flat = {}
    for name, value in raw.model_dump(exclude={"unsure_fields"}).items():
        if isinstance(value, list):
            for number, row in enumerate(value):
                flat.update({f"{name}.{number}.{column}": text or "" for column, text in row.items()})
        else:
            flat[name] = value or ""
    return flat
