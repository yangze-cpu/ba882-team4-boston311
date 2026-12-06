"""Offline checks for include/genai_closure.py: a fake Gemini client, no GCP calls.

    pip install pytest pydantic pyyaml "google-genai>=1.66"
    python -m pytest tests/test_genai_closure.py -q
"""

import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from include import genai_closure as g

ROOT = Path(__file__).resolve().parents[1]


class FakeModels:
    """Answers like Gemini with structured output: JSON matching ClosureLabelBatch."""

    def __init__(self, label_for, skip_ids=()):
        self.label_for, self.skip_ids, self.calls = label_for, set(skip_ids), []

    def generate_content(self, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        lines = contents.splitlines()
        labels = []
        for line in lines:
            i, text = line.split(". ", 1)
            if len(lines) > 1 and int(i) in self.skip_ids:
                continue                       # drop it from the batch, answer it when asked alone
            category = self.label_for(json.loads(text))
            if category is None:
                continue
            labels.append({"id": int(i), "category": category, "reason": f"Says {json.loads(text)[:20]}."})
        return SimpleNamespace(text=json.dumps({"labels": labels}))


def keyword_labeler(text):
    t = text.lower()
    if "duplicate" in t:
        return "duplicate"
    if "notified" in t or "reallocated" in t:
        return "referred_to_other_party"
    if "filled" in t or "repaired" in t:
        return "repaired"
    return "other"


def client(**kw):
    return SimpleNamespace(models=FakeModels(keyword_labeler, **kw))


COMMENTS = [
    "Pothole has been filled.",
    "Violation issued. - We have notified BWSC, and they are scheduling repairs.",
    "Duplicate Request",
    "Roadway has been repaired.",
    "See notes, area has been inspected",
]


def test_comment_hash_matches_bigquery_to_hex_sha256():
    # BigQuery: SELECT TO_HEX(SHA256('Pothole has been filled.'))
    assert g.comment_hash("Pothole has been filled.") == hashlib.sha256(b"Pothole has been filled.").hexdigest()
    assert re.fullmatch(r"[0-9a-f]{64}", g.comment_hash("x"))


def test_labels_every_comment_in_batches():
    c = client()
    rows = g.label_comments(COMMENTS, client=c, model="test-model", batch_size=2)
    assert [r["closure_comments"] for r in rows] == COMMENTS
    assert [r["category"] for r in rows] == [
        "repaired", "referred_to_other_party", "duplicate", "repaired", "other"]
    assert len(c.models.calls) == 3                       # 2 + 2 + 1
    assert {r["model"] for r in rows} == {"test-model"}
    assert {r["prompt_version"] for r in rows} == {g.PROMPT_VERSION}
    assert all(r["comment_hash"] == g.comment_hash(r["closure_comments"]) for r in rows)


def test_request_uses_system_instruction_schema_and_temperature_zero():
    c = client()
    g.label_comments(COMMENTS[:2], client=c, model="m")
    config = c.models.calls[0]["config"]
    assert config.system_instruction == g.SYSTEM_INSTRUCTION
    assert config.temperature == 0
    assert config.response_mime_type == "application/json"
    assert config.response_schema is g.ClosureLabelBatch
    assert c.models.calls[0]["contents"].splitlines()[0] == '0. "Pothole has been filled."'


def test_comment_skipped_in_batch_is_retried_alone():
    c = client(skip_ids={1})
    rows = g.label_comments(COMMENTS[:3], client=c, model="m", batch_size=3)
    assert [r["category"] for r in rows] == ["repaired", "referred_to_other_party", "duplicate"]
    assert len(c.models.calls) == 2                       # the batch, then comment 1 on its own


def test_comment_never_labeled_fails_instead_of_guessing():
    c = SimpleNamespace(models=FakeModels(lambda text: None if "Duplicate" in text else "other"))
    with pytest.raises(RuntimeError, match="no label"):
        g.label_comments(COMMENTS[:3], client=c, model="m")


def test_out_of_range_ids_are_ignored():
    class Wild(FakeModels):
        def generate_content(self, model, contents, config):
            return SimpleNamespace(text=json.dumps({"labels": [
                {"id": 0, "category": "repaired", "reason": "Filled."},
                {"id": 7, "category": "duplicate", "reason": "Not an input."},
            ]}))
    rows = g.label_comments(["Pothole has been filled."], client=SimpleNamespace(models=Wild(None)), model="m")
    assert [r["category"] for r in rows] == ["repaired"]


def test_invalid_category_is_rejected_by_the_schema():
    with pytest.raises(Exception):
        g.ClosureLabelBatch.model_validate({"labels": [{"id": 0, "category": "fixed", "reason": "x"}]})


def test_categories_match_the_dbt_accepted_values():
    source = yaml.safe_load((ROOT / "include/dbt/models/marts/genai/_genai__sources.yml").read_text())
    col = source["sources"][0]["tables"][0]["columns"][0]
    assert col["tests"][0]["accepted_values"]["arguments"]["values"] == list(g.CATEGORIES)


def test_new_comments_query_skips_labeled_wording_and_scopes_to_model_services():
    sql = g.new_comments_sql(limit=50)
    assert "TO_HEX(SHA256(c.closure_comments)) NOT IN" in sql
    assert f"prompt_version = '{g.PROMPT_VERSION}'" in sql
    assert '"Pothole", "Street Light Outage"' in sql
    assert "LIMIT 50" in sql


def test_services_match_dbt_model_services():
    project = yaml.safe_load((ROOT / "include/dbt/dbt_project.yml").read_text())
    assert g.SERVICES == project["vars"]["model_services"]
    assert g.START_DATE == project["vars"]["model_start_date"]
