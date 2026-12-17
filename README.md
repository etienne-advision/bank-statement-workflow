# bank-statement-workflow

A Mistral Workflow that turns bank statement PDFs into one validated, combined
transaction workbook (XLSX).

## Pipeline

```
PDF files (Mistral Files API ids, public URLs, or inline base64)
        │
        ▼
Mistral OCR (mistral-ocr-latest)          ── markdown pages
        │
        ▼
Template engine (deterministic, no LLM)   ── one parser per statement layout:
        │                                   Bank of Kigali (2 layouts), Equity,
        ▼                                   NCBA, I&M
Validation gate                            ── every row must reconcile the
        │                                   running balance; parsed totals must
        ▼                                   match the statement's stated totals
openpyxl                                  ── one Excel table + live summary
        │
        ▼
Combined XLSX uploaded to the Files API, signed download URL returned
```

The workflow is `bank-statement-extractor`. It runs one OCR+parse activity per
file, then one activity that builds the workbook, uploads it and returns the
validation report. Each file is reported separately; an unrecognized file does
not fail the run.

## Input

```json
{
  "file_ids":  ["<mistral-file-id>", "..."],
  "pdf_urls":  ["https://...", "..."],
  "documents": [{"name": "statement.pdf", "base64": "..."}],
  "output_name": "combined-bank-statements.xlsx"
}
```

Upload statement PDFs to the Files API with `purpose="ocr"` first (free OCR on
uploaded files, subject to platform limits), pass public URLs, or send small
PDFs inline as base64 in `documents`. All three lists can be combined.

## Output

The workflow result (JSON) contains:

- `workbook_file_id`, `workbook_filename`, `download_url` (signed, 24h)
- `n_transactions`, `n_statements`
- `statements`: per-statement control totals and `validation` ("OK" or issue list)
- `files`: per-file status, detected template, validation issues

The workbook has two sheets:

- **All Transactions** — every transaction with Bank, Client, Account, Currency,
  Date, Value Date, Reference, Description, Debit, Credit, Balance, Statement
  Period, Source File and a Data Note column flagging every corrected or
  anomalous row (OCR digit misprints auto-corrected from the balance chain,
  printed-but-unapplied charges, row-order anomalies).
- **Summary** — live SUMIFS/COUNTIFS control totals per statement, compared
  with the totals stated in each PDF.

## Adding a new bank layout

Parsers live in `src/worker/parsing/statements.py`. Add a `parse_<bank>`
function that returns `(transactions, statement_metadata)`, register it in
`TEMPLATES` with a signature substring for auto-detection, and validate a real
statement through the chain + stated-totals gate before shipping. The
I&M parser shows the strongest pattern: a min-cost reconstruction of the
running-balance chain constrained by the statement's stated totals, which
resolves OCR digit misprints unambiguously.

## Local development

```bash
pip install -e ".[test]"
pytest
MISTRAL_API_KEY=... python -m worker.entrypoints.worker   # local worker
```

Note: workflow orchestration tests need the Workflows SDK's test server
(`mistralai.workflows.testing`); the tests in `tests/` cover the parsing engine
and workbook builder, which are SDK-independent.

## Deployment

Managed deployment (build from this repository):

- build context: repository root
- Dockerfile: `deploy/docker/Dockerfile.worker`
- the image starts the worker; the platform injects service-account
  authentication (`MISTRAL_SA_TOKEN_PATH`), no API key in the repo
