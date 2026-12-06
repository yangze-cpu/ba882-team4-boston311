"""
GenAI enrichment: classify how each 311 case was closed, from the crew's free-text closure comment.

Why: `case_status = 'Closed'` (and the city's `closure_reason`, mostly "Resolved") hides very different
outcomes. "Pothole has been filled." is a repair; "Violation issued. - We have notified BWSC, and they
are scheduling repairs." means a utility still has to fix it; "Unable to Locate" means nothing was done.
All of them count as closed, and as on time if closed before the target. Gemini reads the comment and
returns one category plus a one-sentence reason, so the warehouse can tell a real fix from a closure.

Same pattern as the course's GenAI notebook (11_Working_with_GenAI): a google-genai client on Vertex AI
(Agent Platform), a system instruction, and structured output from a Pydantic schema with Literal
categories. The model sees a numbered batch of comments and returns one label per number.

Only distinct comments are labeled, keyed by SHA-256 of the text (dbt joins on TO_HEX(SHA256(...))), and
only ones not labeled before, so a weekly run sends just the new wording.

Try it from Cloud Shell with your own login (no writes):
    pip install "google-genai>=1.66" google-cloud-bigquery
    python -m include.genai_closure --sample 20
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

GCP_PROJECT = os.environ.get("GCP_PROJECT", "ba882-team4-boston311")
GENAI_LOCATION = os.environ.get("GENAI_LOCATION", "global")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.7-flash")
GENAI_DATASET = os.environ.get("GENAI_DATASET", "genai")
LABELS_TABLE = "closure_comment_labels"

# The services the overdue model covers (dbt var model_services) and its start date (model_start_date).
# Kept in step with include/dbt/dbt_project.yml.
SERVICES = [s.strip() for s in os.environ.get("GENAI_SERVICES", "Pothole,Street Light Outage").split(",")]
START_DATE = os.environ.get("GENAI_START_DATE", "2026-05-01")

BATCH_SIZE = int(os.environ.get("GENAI_BATCH_SIZE", "40"))
MAX_COMMENTS_PER_RUN = int(os.environ.get("GENAI_MAX_COMMENTS", "3000"))
PROMPT_VERSION = "v1"   # bump when the instruction or the categories change; old labels stay traceable

Category = Literal[
    "repaired",
    "referred_to_other_party",
    "no_issue_found",
    "duplicate",
    "completed_no_detail",
    "other",
]
CATEGORIES: tuple[str, ...] = Category.__args__

SYSTEM_INSTRUCTION = """
You are an analyst for the City of Boston's 311 service. Each input line is the closure comment a city
crew wrote when closing a Pothole or Street Light Outage request. Classify how the case was actually
closed, using exactly one category:

- repaired: the comment says the crew physically fixed the problem (pothole filled or patched, roadway
  repaired, fixture or photo cell replaced or installed, light restored after work).
- referred_to_other_party: the work was passed to someone else and is not done by the city yet: a
  utility or contractor was notified or issued a violation (BWSC, National Grid, Eversource, "the utility
  responsible"), reallocated to a non-City stakeholder, or the location is private property.
- no_issue_found: the crew found nothing to fix: no issue found, unable to locate, could not locate,
  light is on with no trouble found, no violation found.
- duplicate: the request duplicates another case (even if the other case was then fixed).
- completed_no_detail: says the request or task was completed or resolved but gives no detail of what
  was done (e.g. "Completed by Task", "Request Completed", "Case Resolved").
- other: anything that fits none of the above.

If a comment mixes signals, pick what happened to THIS request: "Violation issued. - We have notified
BWSC" is referred_to_other_party, not repaired. "light is on" alone with no work described is
no_issue_found.

Return one label for every input id, with a reason of one short sentence quoting the key words.
""".strip()


class ClosureLabel(BaseModel):
    id: int = Field(description="The number of the input comment.")
    category: Category
    reason: str = Field(description="One short sentence explaining the category.")


class ClosureLabelBatch(BaseModel):
    labels: list[ClosureLabel]


def comment_hash(text: str) -> str:
    """Same key as BigQuery's TO_HEX(SHA256(text)), so dbt can join labels back to cases."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def make_client():
    from google import genai

    return genai.Client(enterprise=True, project=GCP_PROJECT, location=GENAI_LOCATION)


def _prompt(comments: list[str]) -> str:
    return "\n".join(f"{i}. {json.dumps(c, ensure_ascii=False)}" for i, c in enumerate(comments))


def _call(client, comments: list[str], model: str) -> dict[int, ClosureLabel]:
    from google.genai import types

    response = client.models.generate_content(
        model=model,
        contents=_prompt(comments),
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0,
            response_mime_type="application/json",
            response_schema=ClosureLabelBatch,
        ),
    )
    batch = ClosureLabelBatch.model_validate_json(response.text)
    return {label.id: label for label in batch.labels if 0 <= label.id < len(comments)}


def label_comments(comments: list[str], client=None, model: str = GEMINI_MODEL,
                   batch_size: int = BATCH_SIZE) -> list[dict]:
    """Label each comment. Returns one row per comment, ready for BigQuery.

    A comment the model skips in its batch is sent again on its own; if it is still missing it fails
    the task, so a gap never lands silently as a wrong label.
    """
    client = client or make_client()
    labeled_at = datetime.now(timezone.utc).isoformat()
    rows = []
    for start in range(0, len(comments), batch_size):
        batch = comments[start:start + batch_size]
        got = _call(client, batch, model)
        for i, text in enumerate(batch):
            label = got.get(i) or _call(client, [text], model).get(0)
            if label is None:
                raise RuntimeError(f"{model} returned no label for comment: {text[:120]!r}")
            rows.append({
                "comment_hash": comment_hash(text),
                "closure_comments": text,
                "category": label.category,
                "reason": label.reason.strip(),
                "model": model,
                "prompt_version": PROMPT_VERSION,
                "labeled_at": labeled_at,
            })
        print(f"labeled {min(start + batch_size, len(comments))}/{len(comments)}")
    return rows


# ---------------------------------------------------------------------------- BigQuery

def labels_table_id() -> str:
    return f"{GCP_PROJECT}.{GENAI_DATASET}.{LABELS_TABLE}"


def ensure_labels_table(bq) -> None:
    from google.cloud import bigquery

    dataset = bigquery.Dataset(f"{GCP_PROJECT}.{GENAI_DATASET}")
    dataset.location = "US"
    bq.create_dataset(dataset, exists_ok=True)
    schema = [
        bigquery.SchemaField("comment_hash", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("closure_comments", "STRING"),
        bigquery.SchemaField("category", "STRING"),
        bigquery.SchemaField("reason", "STRING"),
        bigquery.SchemaField("model", "STRING"),
        bigquery.SchemaField("prompt_version", "STRING"),
        bigquery.SchemaField("labeled_at", "TIMESTAMP"),
    ]
    bq.create_table(bigquery.Table(labels_table_id(), schema=schema), exists_ok=True)


def new_comments_sql(limit: int = MAX_COMMENTS_PER_RUN) -> str:
    services = ", ".join(json.dumps(s) for s in SERVICES)
    return f"""
    SELECT DISTINCT c.closure_comments
    FROM `{GCP_PROJECT}.boston311.fct_cases` c
    WHERE c.case_status = 'Closed'
      AND c.closure_comments IS NOT NULL
      AND c.service_name IN ({services})
      AND c.open_date >= TIMESTAMP('{START_DATE}')
      AND TO_HEX(SHA256(c.closure_comments)) NOT IN (
        SELECT comment_hash FROM `{labels_table_id()}` WHERE prompt_version = '{PROMPT_VERSION}')
    ORDER BY c.closure_comments
    LIMIT {int(limit)}"""


def fetch_new_comments(bq, limit: int = MAX_COMMENTS_PER_RUN) -> list[str]:
    return [row.closure_comments for row in bq.query(new_comments_sql(limit)).result()]


def append_labels(bq, rows: list[dict]) -> int:
    from google.cloud import bigquery

    if not rows:
        return 0
    job = bq.load_table_from_json(
        rows, labels_table_id(),
        job_config=bigquery.LoadJobConfig(write_disposition=bigquery.WriteDisposition.WRITE_APPEND),
    )
    job.result()
    return job.output_rows


# ---------------------------------------------------------------------------- CLI

def _cli() -> None:
    parser = argparse.ArgumentParser(description="Label a sample of 311 closure comments with Gemini.")
    parser.add_argument("--sample", type=int, default=20, help="how many distinct comments to label")
    parser.add_argument("--write", action="store_true", help="also append the labels to BigQuery")
    args = parser.parse_args()

    from google.cloud import bigquery

    bq = bigquery.Client(project=GCP_PROJECT)
    ensure_labels_table(bq)
    comments = fetch_new_comments(bq, limit=args.sample)
    print(f"{len(comments)} unlabeled comments, model {GEMINI_MODEL}\n")
    rows = label_comments(comments)
    for r in rows:
        print(f"[{r['category']:<24}] {r['closure_comments'][:70]!r}\n{'':27}{r['reason']}")
    if args.write:
        print(f"\nappended {append_labels(bq, rows)} rows to {labels_table_id()}")


if __name__ == "__main__":
    _cli()
