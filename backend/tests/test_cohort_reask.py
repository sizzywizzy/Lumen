"""A live reply that skips cohorts is asked for them once more, and says so.

Found by running the audience evaluation: the model answered a batch of five
cohorts with one verdict, and the other four took sample output in silence."""
import json

from domains.launch.agents import audience_sim
from services import llm

COHORTS = [
    {"cohort_id": f"COH_{n:02d}", "size": 8, "age_band_name": "25-34", "markets": ["US"],
     "market_bloc_name": "North America", "genre_affinity": "genre_fan",
     "common_genres": ["Drama"], "taste_mix": {}, "pacing_mix": {}}
    for n in range(1, 6)
]
OFFLINE = {"score": 5}


def _ask(monkeypatch, answer):
    """Route every cohort call to `answer(ids asked for)`; returns the calls made."""
    calls = []

    def traced(prompt, *, tier="flash", system=None, mock=None, **_):
        asked = [c["cohort_id"] for c in mock["cohorts"]]
        calls.append(asked)
        reply = answer(asked, len(calls))
        if reply is None:
            return mock, {"live": False, "source": llm.MOCK, "error": "RateLimitError: 429 slow down"}
        return {"cohorts": [{"cohort_id": i, "score": 9} for i in reply]}, {
            "live": True, "source": "groq", "provider": "groq", "model": "m"}

    monkeypatch.setattr(llm.config, "has_llm", lambda: True)
    monkeypatch.setattr(llm, "generate_json_traced", traced)
    trace = []
    verdicts, live, batches = audience_sim.elicit_cohorts(
        COHORTS, brief="FILM", system="S", offline=lambda c: dict(OFFLINE), trace=trace, stage="t")
    return verdicts, trace[-1], calls


def test_skipped_cohorts_are_asked_for_again(monkeypatch):
    # First reply covers one cohort of five; the second covers whatever it is asked.
    verdicts, stage, calls = _ask(monkeypatch, lambda asked, n: asked[:1] if n == 1 else asked)

    assert calls == [[c["cohort_id"] for c in COHORTS], ["COH_02", "COH_03", "COH_04", "COH_05"]]
    assert all(v["score"] == 9 and not v.get("_degraded") for v in verdicts.values())
    assert stage["reasked_batches"] == 1
    assert "all answered" in json.dumps(stage["problems"])


def test_the_second_ask_is_the_last(monkeypatch):
    verdicts, stage, calls = _ask(monkeypatch, lambda asked, n: asked[:1])

    assert len(calls) == 2  # the batch, then one re-ask; never a third
    degraded = sorted(k for k, v in verdicts.items() if v.get("_degraded"))
    assert degraded == ["COH_03", "COH_04", "COH_05"]
    assert "still on sample output" in stage["problems"][-1]


def test_a_complete_reply_costs_no_second_call(monkeypatch):
    verdicts, stage, calls = _ask(monkeypatch, lambda asked, n: asked)

    assert len(calls) == 1
    assert "problems" not in stage and "reasked_batches" not in stage


def test_a_batch_no_model_answered_records_why_and_is_not_asked_again(monkeypatch):
    verdicts, stage, calls = _ask(monkeypatch, lambda asked, n: None)

    assert len(calls) == 1  # a rate limit is not a skipped cohort; asking again spends the quota
    assert stage["live"] is False
    assert "429" in stage["problems"][0]
