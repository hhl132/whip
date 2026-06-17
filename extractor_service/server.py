"""Whip extractor + summarizer service.

FastAPI service the Node app calls to extract a citizen's policy-area interests,
classify a bill's policy area and sub-issue, and summarize a bill. Carries its
own copy of the taxonomy (data/expanded_policy_areas.json) so it runs without
the research codebase. Reads ANTHROPIC_API_KEY from the app's .env one dir up.

    python server.py          # or: uvicorn server:app --port 8000
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal, Optional

import anthropic
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
import inference as _inference_module
from pydantic import BaseModel

MODEL = "claude-opus-4-8"

HERE = Path(__file__).resolve().parent
TAXONOMY_PATH = HERE / "data" / "expanded_policy_areas.json"
APP_ROOT = HERE.parent  # whip/app — where .env lives

# ANTHROPIC_API_KEY comes from the app's .env (teammates add their own).
load_dotenv(APP_ROOT / ".env")

Position = Literal["for", "against"]


# ── Extraction models ──
class PolicyAreaExtraction(BaseModel):
    policy_area: str
    subissue: str
    position: Optional[Position]
    rationale: str


class PolicyAreaExtractions(BaseModel):
    interests: list[PolicyAreaExtraction]


@lru_cache(maxsize=1)
def load_taxonomy() -> dict[str, list[dict]]:
    """The {policy_area: [{name, description}, ...]} map, cached."""
    if not TAXONOMY_PATH.exists():
        raise FileNotFoundError(f"Taxonomy not found at {TAXONOMY_PATH}")
    return json.loads(TAXONOMY_PATH.read_text())


def _taxonomy_block(taxonomy: dict[str, list[dict]]) -> str:
    """One line per policy area with its sub-issue names, for prompt grounding."""
    lines = []
    for area, subissues in taxonomy.items():
        names = "; ".join(subissue["name"] for subissue in subissues)
        lines.append(f"- {area}: {names}")
    return "\n".join(lines)


def _system_prompt(taxonomy: dict[str, list[dict]]) -> str:
    block = _taxonomy_block(taxonomy)
    return f"""You map a citizen's description of what they care about onto a fixed taxonomy of congressional policy areas.

Here are the policy areas, each followed by its sub-issues:

{block}

A person often cares about several distinct things. Return one entry per genuinely distinct interest they express. Rules:
- `policy_area` MUST be one of the policy-area names above, copied exactly.
- `subissue` should be the single best-matching sub-issue name from under that policy area, copied exactly, or "" if none is a clear fit.
- `position` is "for" if they support or want action on that cause, "against" if they oppose it or want it rolled back; default to "for" if genuinely unclear.
- `rationale` is one short sentence explaining the choice.
- Merge near-duplicates: if two things they mention land on the same policy area and sub-issue, return a single entry.
- Only include interests actually grounded in the text. If nothing genuinely fits the taxonomy, return an empty list."""


def extract_policy_areas(text: str) -> list[PolicyAreaExtraction]:
    """Pull every distinct policy-area interest (+ stance) from citizen free text."""
    taxonomy = load_taxonomy()
    client = anthropic.Anthropic()
    response = client.messages.parse(
        model=MODEL,
        max_tokens=8000,
        thinking={"type": "adaptive"},
        system=_system_prompt(taxonomy),
        messages=[{"role": "user", "content": f"Citizen's description:\n{text}"}],
        output_format=PolicyAreaExtractions,
    )
    return response.parsed_output.interests


# ── Bill classification ──
# The one best-fitting policy area and sub-issue for a bill, for sub-issue
# filtering. (The extractor above returns a list of interests with a stance.)


class BillClassification(BaseModel):
    policy_area: str
    subissue: str


def _classifier_system_prompt(taxonomy: dict[str, list[dict]]) -> str:
    block = _taxonomy_block(taxonomy)
    return f"""You classify a congressional bill into a single policy area and sub-issue from a fixed taxonomy.

Here are the policy areas, each followed by its sub-issues:

{block}

Pick the one policy area and the one sub-issue that best capture the bill's primary subject. Rules:
- `policy_area` MUST be one of the policy-area names above, copied exactly.
- `subissue` MUST be the single best-matching sub-issue name under that policy area, copied exactly.
- Judge the bill by what it actually does, not by incidental mentions. If a bill touches several areas, choose the one its operative provisions center on.
- Only return "" for `subissue` if no sub-issue under the chosen area is a reasonable fit."""


def classify_bill(text: str) -> BillClassification:
    """Determine the single policy area + sub-issue a bill belongs to."""
    taxonomy = load_taxonomy()
    client = anthropic.Anthropic()
    response = client.messages.parse(
        model=MODEL,
        max_tokens=4000,
        thinking={"type": "adaptive"},
        system=_classifier_system_prompt(taxonomy),
        messages=[{"role": "user", "content": f"Bill:\n{text}"}],
        output_format=BillClassification,
    )
    return response.parsed_output


# ── Summarization ──
# Cap text sent to the model to bound latency and cost on long bills.
MAX_BILL_CHARS = 80_000


class BillSummary(BaseModel):
    policy_area: str
    position: Position
    relevant: bool
    summary: str


SUMMARIZER_SYSTEM_PROMPT = """You are explaining a congressional bill to a regular person who has no background in this policy area or in how Congress works.

You will be given a bill text, a policy area the person cares about, and their stated position (for or against the policy area).

First, decide whether the bill is meaningfully relevant to the given policy area:
- If the bill does not substantively touch the policy area, set `relevant` to false and write a one-sentence summary noting why.
- If it does, set `relevant` to true and write a 3-5 sentence summary that:
  1. Says in plain English what the bill does in the parts that touch the policy area. Avoid jargon. If you must use a technical term or agency name (e.g. FERC, reconciliation, dispatchable), explain it in the same sentence in everyday words.
  2. Leads with the so-what: the real-world impact on people, prices, services, jobs, safety, or whatever the bill actually changes. Be concrete, not abstract — "this would likely slow down new solar farms getting built" beats "this would reorder interconnection queue priorities."
  3. Frames why someone with the stated position should care: what does this bill advance or threaten for them? Make the stake obvious.

Write the way you'd explain it to a friend at dinner, not the way a policy memo reads. Stay factual about what the bill actually does — the framing is about which provisions matter and what they mean in practice, not advocacy.

Echo the policy_area and position fields back exactly as provided in the user message."""


def summarize_bill(bill_text: str, policy_area: str, position: Position) -> BillSummary:
    """Summarize a bill through the lens of a policy area and the citizen's stance."""
    client = anthropic.Anthropic()
    user_message = (
        f"Policy area: {policy_area}\n"
        f"Position: {position}\n\n"
        f"Bill text:\n{bill_text[:MAX_BILL_CHARS]}"
    )
    response = client.messages.parse(
        model=MODEL,
        max_tokens=16000,
        thinking={"type": "adaptive"},
        system=SUMMARIZER_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_message}],
        output_format=BillSummary,
    )
    return response.parsed_output


# ── HTTP API ──
app = FastAPI(title="Whip policy-area extractor")


class ExtractRequest(BaseModel):
    text: str


class Interest(BaseModel):
    policyArea: str
    subissue: str
    position: Optional[str]
    rationale: str


class ExtractResponse(BaseModel):
    interests: list[Interest]


@app.get("/health")
def health() -> dict:
    return {"ok": True, "hasApiKey": bool(os.getenv("ANTHROPIC_API_KEY"))}


@app.post("/extract", response_model=ExtractResponse)
def extract(req: ExtractRequest) -> ExtractResponse:
    text = (req.text or "").strip()
    if not text:
        return ExtractResponse(interests=[])
    results = extract_policy_areas(text)
    interests = [
        Interest(
            policyArea=extraction.policy_area,
            subissue=extraction.subissue,
            position=extraction.position,
            rationale=extraction.rationale,
        )
        for extraction in results
        if extraction.policy_area  # drop empty/no-match entries
    ]
    return ExtractResponse(interests=interests)


class ClassifyRequest(BaseModel):
    text: str


class ClassifyResponse(BaseModel):
    policyArea: str
    subissue: str


@app.post("/classify", response_model=ClassifyResponse)
def classify(req: ClassifyRequest) -> ClassifyResponse:
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="Bill text is empty")
    result = classify_bill(text)
    return ClassifyResponse(policyArea=result.policy_area, subissue=result.subissue)


class SummarizeRequest(BaseModel):
    text: str
    policyArea: str
    position: Position = "for"


class SummarizeResponse(BaseModel):
    policyArea: str
    position: Position
    relevant: bool
    summary: str


@app.post("/summarize", response_model=SummarizeResponse)
def summarize(req: SummarizeRequest) -> SummarizeResponse:
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="Bill text is empty")
    result = summarize_bill(text, req.policyArea, req.position)
    return SummarizeResponse(
        policyArea=result.policy_area,
        position=result.position,
        relevant=result.relevant,
        summary=result.summary,
    )


# ── Vote prediction ────────────────────────────────────────────────────────

class PredictBill(BaseModel):
    policyArea: str
    billType: Optional[str] = None
    wordCount: Optional[int] = None
    sponsorParty: Optional[str] = None
    sponsorAge: Optional[float] = None
    sponsorGender: Optional[str] = None


class PredictMember(BaseModel):
    bioguideId: str
    icpsr: Optional[str] = None
    party: Optional[str] = None


class PredictionResult(BaseModel):
    bioguideId: str
    vote: str
    probability: float


class PredictRequest(BaseModel):
    bill: PredictBill
    members: list[PredictMember]


class PredictResponse(BaseModel):
    predictions: list[PredictionResult]


@app.post("/predict", response_model=PredictResponse)
def predict_votes(req: PredictRequest) -> PredictResponse:
    try:
        results = _inference_module.predict(
            bill=req.bill.model_dump(),
            members=[m.model_dump() for m in req.members],
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return PredictResponse(predictions=[PredictionResult(**r) for r in results])


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("EXTRACTOR_PORT", "8000"))
    uvicorn.run(app, host="127.0.0.1", port=port)
