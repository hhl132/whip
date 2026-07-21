"""Tests for the /draft endpoint (LLM mocked — no real API calls)."""
import server
from fastapi.testclient import TestClient

client = TestClient(server.app)

PAYLOAD = {
    "billId": "H.R.2090",
    "billTitle": "Clean Energy Innovation Act",
    "billText": "A bill to expand solar deployment. It streamlines permitting.",
    "repName": "Smith, Jane",
    "repTitle": "Senator",
    "state": "California",
    "stance": "support",
    "tone": "passionate",
    "interests": ["Energy — Solar power"],
    "predictedVote": {"label": "nay", "probability": 0.78},
}


def _fake_letter(subject="A subject line", body="Dear Senator Smith, [Your Name]"):
    return server.DraftLetter(subject=subject, body=body)


def test_draft_returns_200_and_shape(monkeypatch):
    monkeypatch.setattr(server._llm, "has_api_key", lambda: True)
    monkeypatch.setattr(server._llm, "parse_structured", lambda **kw: _fake_letter())
    resp = client.post("/draft", json=PAYLOAD)
    assert resp.status_code == 200
    data = resp.json()
    assert set(data.keys()) == {"subject", "body"}
    assert data["body"]


def test_draft_no_api_key_returns_503(monkeypatch):
    monkeypatch.setattr(server._llm, "has_api_key", lambda: False)
    resp = client.post("/draft", json=PAYLOAD)
    assert resp.status_code == 503


def test_draft_empty_text_returns_422(monkeypatch):
    monkeypatch.setattr(server._llm, "has_api_key", lambda: True)
    monkeypatch.setattr(server._llm, "parse_structured", lambda **kw: _fake_letter())
    payload = {**PAYLOAD, "billText": "   "}
    resp = client.post("/draft", json=payload)
    assert resp.status_code == 422


def test_tone_truncated_to_200_chars(monkeypatch):
    captured = {}
    monkeypatch.setattr(server._llm, "has_api_key", lambda: True)
    def _capture(**kw):
        captured["user_message"] = kw["user_message"]
        return _fake_letter()
    monkeypatch.setattr(server._llm, "parse_structured", _capture)
    long_tone = "x" * 250
    resp = client.post("/draft", json={**PAYLOAD, "tone": long_tone})
    assert resp.status_code == 200
    # The truncated tone (200 x's) appears; the 201-char run does not.
    assert ("x" * 200) in captured["user_message"]
    assert ("x" * 201) not in captured["user_message"]
