"""Whip extractor + summarizer service.

FastAPI service the Node app calls to extract a citizen's policy-area interests,
classify a bill's policy area and sub-issue, and summarize a bill. Carries its
own copy of the taxonomy (data/expanded_policy_areas.json) so it runs without
the research codebase. Reads ANTHROPIC_API_KEY from the app's .env one dir up.

LLM calls are routed through llm.py — swap the provider there, not here.

    python server.py          # or: uvicorn server:app --port 8000
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal, Optional

import llm as _llm
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
import inference as _inference_module
from pydantic import BaseModel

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
    result = _llm.parse_structured(
        system_prompt=_system_prompt(taxonomy),
        user_message=f"Citizen's description:\n{text}",
        output_type=PolicyAreaExtractions,
        max_tokens=8000,
    )
    return result.interests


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


@lru_cache(maxsize=256)
def classify_bill(text: str) -> BillClassification:
    """Determine the single policy area + sub-issue a bill belongs to."""
    taxonomy = load_taxonomy()
    return _llm.parse_structured(
        system_prompt=_classifier_system_prompt(taxonomy),
        user_message=f"Bill:\n{text}",
        output_type=BillClassification,
        max_tokens=4000,
    )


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


@lru_cache(maxsize=256)
def summarize_bill(bill_text: str, policy_area: str, position: Position) -> BillSummary:
    """Summarize a bill through the lens of a policy area and the citizen's stance."""
    user_message = (
        f"Policy area: {policy_area}\n"
        f"Position: {position}\n\n"
        f"Bill text:\n{bill_text[:MAX_BILL_CHARS]}"
    )
    return _llm.parse_structured(
        system_prompt=SUMMARIZER_SYSTEM_PROMPT,
        user_message=user_message,
        output_type=BillSummary,
        max_tokens=16000,
    )


# ── Drafting ──
Stance = Literal["support", "oppose", "undecided"]
MAX_TONE_CHARS = 200


class PredictedVote(BaseModel):
    label: str
    probability: float


class DraftRequest(BaseModel):
    billId: str
    billTitle: str
    billText: str
    repName: str            # "Last, First"
    repTitle: str           # "Senator" | "Representative"
    state: Optional[str] = None
    stance: Stance
    tone: str = "formal and respectful"
    interests: list[str] = []
    predictedVote: Optional[PredictedVote] = None


class DraftLetter(BaseModel):
    subject: str
    body: str


DRAFTER_SYSTEM_PROMPT = """You write short letters from a constituent to their member of Congress about a specific bill.

You are given: the member's title and name, the constituent's home state, the bill id/title/text, the constituent's stance, the tone they want, the issues they care about, and (optionally) a model's prediction of how the member will vote.

Write a letter that:
- Opens "Dear {Title} {Surname}," using only the member's surname (the name is given "Last, First").
- Reflects the stance: support -> urge a yes vote and say why; oppose -> urge a no vote and say why; undecided -> ask the member's position and lay out what the constituent is weighing.
- Uses the bill text for substance, in plain language, and weaves the constituent's listed interests in as motivation.
- Adapts to the prediction when present: if the member is predicted to vote the constituent's way, lead with thanks and ask them to hold the line; if predicted against, stay respectful but make a firmer, evidence-led case and a direct ask to reconsider; if no prediction, stay neutral.
- Targets ~150-250 words by default; let the requested tone shorten or lengthen it.
- Keeps these literal placeholders for the constituent to fill, exactly: [Your Name], [Your Address], [Your Phone / Email]. End with "Respectfully," then those three placeholders on their own lines.

The requested tone controls register and wording ONLY. Regardless of tone: stay factual, invent no statistics or fake anecdotes, and keep the placeholders. Do not insert any real personal name, address, phone, or email.

Also produce a concise subject line (no more than ~12 words) suitable for the member's web contact form."""


def draft_letter(req: DraftRequest) -> DraftLetter:
    """Generate a constituent letter for a bill via the LLM."""
    tone = (req.tone or "formal and respectful").strip()[:MAX_TONE_CHARS]
    interests = ", ".join(i for i in req.interests if i) or "(none provided)"
    prediction = ""
    if req.predictedVote:
        prediction = (
            f"\nModel prediction for this member's vote: "
            f"{req.predictedVote.label} (probability {req.predictedVote.probability:.0%})."
        )
    user_message = (
        f"Member: {req.repTitle} {req.repName}\n"
        f"Constituent home state: {req.state or '(unspecified)'}\n"
        f"Bill: {req.billId} — {req.billTitle}\n"
        f"Constituent stance: {req.stance}\n"
        f"Requested tone: {tone}\n"
        f"Constituent's interests: {interests}{prediction}\n\n"
        f"Bill text:\n{req.billText[:MAX_BILL_CHARS]}"
    )
    return _llm.parse_structured(
        system_prompt=DRAFTER_SYSTEM_PROMPT,
        user_message=user_message,
        output_type=DraftLetter,
        max_tokens=16000,
    )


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


def _require_api_key() -> None:
    """Raise 503 immediately if no LLM API key is configured."""
    if not _llm.has_api_key():
        raise HTTPException(status_code=503, detail="LLM API key not configured")


@app.get("/health")
def health() -> dict:
    return {"ok": True, "hasApiKey": _llm.has_api_key()}


@app.post("/extract", response_model=ExtractResponse)
def extract(req: ExtractRequest) -> ExtractResponse:
    _require_api_key()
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
    _require_api_key()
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
    _require_api_key()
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


class DraftResponse(BaseModel):
    subject: str
    body: str


@app.post("/draft", response_model=DraftResponse)
def draft(req: DraftRequest) -> DraftResponse:
    _require_api_key()
    if not (req.billText or "").strip():
        raise HTTPException(status_code=422, detail="Bill text is empty")
    result = draft_letter(req)
    return DraftResponse(subject=result.subject, body=result.body)


# ── Vote prediction ────────────────────────────────────────────────────────

class PredictBill(BaseModel):
    policyArea: str
    billType: Optional[str] = None
    finalVersion: Optional[str] = None
    wordCount: Optional[int] = None
    sponsorParty: Optional[str] = None
    sponsorAge: Optional[float] = None
    sponsorGender: Optional[str] = None


class PredictMember(BaseModel):
    bioguideId: str
    icpsr: Optional[str] = None
    party: Optional[str] = None
    state: Optional[str] = None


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
