"""bank-statement-extractor: bank statement PDFs -> validated combined XLSX.

Pipeline (one activity per side effect, deterministic orchestration):
  1. extract_statements  OCR each PDF (Mistral OCR) and parse it with the
                         template engine (running-balance chain + stated
                         totals validation)
  2. build_workbook       combine every parsed statement into one XLSX,
                         upload it to the Files API and return a signed
                         download URL plus the validation report

Input:
  file_ids    Mistral Files API ids of statement PDFs (upload with
              purpose="ocr")
  pdf_urls    public URLs of statement PDFs (alternative to file_ids)
  documents   inline statement PDFs, base64-encoded ({name, base64});
              uploaded to the Files API by the worker, then OCRed
  output_name base name of the produced workbook (default
              "combined-bank-statements.xlsx")
"""
import base64
from datetime import timedelta

import mistralai.workflows as workflows
from mistralai.workflows import Depends
from mistralai.workflows.client import get_mistral_client
from pydantic import BaseModel, Field

from worker.parsing import UnsupportedDocumentError, parse_document
from worker.parsing.workbook import build_workbook_bytes

OCR_MODEL = "mistral-ocr-latest"


class InlineDocument(BaseModel):
    name: str = "statement.pdf"
    base64: str = Field(description="Raw PDF bytes, base64-encoded")


class StatementInput(BaseModel):
    file_ids: list[str] = Field(default_factory=list,
                                description="Mistral Files API ids of statement PDFs (purpose='ocr')")
    pdf_urls: list[str] = Field(default_factory=list,
                                 description="Public URLs of statement PDFs")
    documents: list[InlineDocument] = Field(default_factory=list,
                                            description="Inline statement PDFs, base64-encoded")
    output_name: str = "combined-bank-statements.xlsx"


def _pages_from_ocr(ocr_response):
    return [(f"page-{p.index}", p.markdown) for p in ocr_response.pages]


def _file_summary(doc: dict) -> dict:
    v = doc["validation"]
    return {
        "template": doc["template"],
        "bank": doc["bank"],
        "n_transactions": len(doc["transactions"]),
        "n_statements": len(doc["statements"]),
        "validation_issues": v["issues"],
        "rounding_quirks": v["quirks"],
        "order_anomalies": v["order_anomalies"],
    }


@workflows.activity(start_to_close_timeout=timedelta(minutes=10),
                    retry_policy_max_attempts=3)
async def extract_statements(src_name: str = "statement.pdf", file_id: str = "",
                             pdf_url: str = "", b64: str = "",
                             client=Depends(get_mistral_client)) -> dict:
    """OCR one PDF and parse it. Returns the parsed document or an error record."""
    if file_id:
        document = {"type": "file", "file_id": file_id}
    elif pdf_url:
        document = {"type": "document_url", "document_url": pdf_url}
    else:
        # Inline base64 PDF: stage it on the Files API, then OCR by file id.
        uploaded = await client.files.upload_async(
            file={"file_name": src_name, "content": base64.b64decode(b64)},
            purpose="ocr",
        )
        document = {"type": "file", "file_id": uploaded.id}
    ocr_response = await client.ocr.process_async(
        model=OCR_MODEL,
        document=document,
        include_blocks=False,
    )
    pages = _pages_from_ocr(ocr_response)
    try:
        doc = parse_document(pages, src_name=src_name)
    except UnsupportedDocumentError as exc:
        return {"source": src_name, "status": "error",
                "error": f"unsupported document: {exc}"}
    out = _file_summary(doc)
    out.update({"source": src_name, "status": "ok",
                "transactions": doc["transactions"],
                "statements": doc["statements"]})
    return out


@workflows.activity(start_to_close_timeout=timedelta(minutes=10),
                   retry_policy_max_attempts=3)
async def build_workbook(docs: list, output_name: str = "combined-bank-statements.xlsx",
                        client=Depends(get_mistral_client)) -> dict:
    """Combine parsed documents into one workbook and upload it to the Files API."""
    ok_docs = [d for d in docs if d["status"] == "ok"]
    all_tx = [t for d in ok_docs for t in d["transactions"]]
    all_stmts = [s for d in ok_docs for s in d["statements"]]
    if not all_tx:
        return {"status": "error",
                "error": "no recognizable bank statement in the provided files",
                "files": [{k: v for k, v in d.items() if k not in ("transactions", "statements")}
                          for d in docs]}
    xlsx_bytes = build_workbook_bytes(all_tx, all_stmts)
    uploaded = await client.files.upload_async(
        file={"file_name": output_name, "content": xlsx_bytes},
        purpose="ocr",
    )
    signed = await client.files.get_signed_url_async(file_id=uploaded.id, expiry=24)
    per_statement = []
    for d in ok_docs:
        for s in d["validation"]["statements"]:
            per_statement.append({k: s[k] for k in (
                "bank", "client", "account", "period", "currency", "n_transactions",
                "total_debits", "total_credits", "stated_debits", "stated_credits",
                "validation", "issues")})
    return {
        "status": "ok",
        "workbook_file_id": uploaded.id,
        "workbook_filename": output_name,
        "download_url": signed.url,
        "n_transactions": len(all_tx),
        "n_statements": len(all_stmts),
        "statements": per_statement,
        "files": [{k: v for k, v in d.items() if k not in ("transactions", "statements")}
                  for d in docs],
    }


@workflows.workflow.define(name="bank-statement-extractor")
class BankStatementWorkflow:
    @workflows.workflow.entrypoint
    async def run(self, input: StatementInput) -> dict:
        docs = []
        for file_id in input.file_ids:
            docs.append(await extract_statements(src_name=file_id, file_id=file_id))
        for pdf_url in input.pdf_urls:
            docs.append(await extract_statements(src_name=pdf_url, pdf_url=pdf_url))
        for d in input.documents:
            docs.append(await extract_statements(src_name=d.name, b64=d.base64))
        return await build_workbook(docs, input.output_name)
