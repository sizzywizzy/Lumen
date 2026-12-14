"""Audience Simulation Agent (Phase V).

A staged agent workflow, not a chat wrapper:

  1. analyse_material   — one grounded read of the supplied script/synopsis
  2. build_panel        — N seeded personas from a configurable distribution
  3. simulate_cohorts   — batched LLM elicitation, one voice per cohort
  4. derive_individuals — expand cohort verdicts to N individual responses
  5. aggregate          — segment breakdowns, distribution, polarization
  6. cultural_scan      — per-market risk review (optionally web-grounded)
  7. pr_recommendations — synthesis for a human to weigh

HOW 500 RESPONSES ARE PRODUCED (see docstring of `derive_individuals`):
the LLM reasons once per *cohort* (<=28 of them, ~6 batched calls), then each
persona's individual response is derived from its cohort's verdict plus a
deterministic, explainable adjustment computed from the traits that vary
*within* that cohort — pacing tolerance, story preference, openness, taste,
familiarity, content sensitivity — and a seeded per-persona jitter.

That is a documented hybrid, and it is labelled as such everywhere it surfaces.
It is emphatically not 500 copies of one answer: every persona carries its own
dimension vector, and the spread within a cohort is driven by its members'
distinct attributes.
"""
import hashlib
import json
import statistics
from typing import Callable, Optional

from core import config, llm_output
from core.audience import personas as panel_lib
from core.messaging.envelope import broadcast, log_event, make_envelope, make_reply
from core.orchestrator.state import GlobalState
from domains.launch import audience_prompts as P
from services import llm, tavily_client

COHORTS_PER_CALL = 5

# Dimensions we can score, and how much each contributes to a viewer's overall.
DIMENSION_WEIGHTS = {
    "story": 0.20, "characters": 0.18, "pacing": 0.14, "emotional_impact": 0.12,
    "originality": 0.10, "entertainment": 0.12, "dialogue": 0.06,
    "ending": 0.04, "genre_satisfaction": 0.04, "acting_potential": 0.0,
}


DEFAULT_DIMENSIONS = ["story", "characters", "pacing", "entertainment"]


def evaluable_dimensions(analysis: dict) -> list[str]:
    """The dimensions this material can honestly support a score on.

    The model proposes them in `evaluable_dimensions` (a synopsis cannot speak
    to dialogue; a full script can), and anything it names that carries no
    weight is dropped. One definition, because the cohort prompt and the
    per-persona expansion must score the same list or the weighted overall is
    computed over dimensions nobody scored.
    """
    named = [d for d in (analysis.get("evaluable_dimensions") or []) if d in DIMENSION_WEIGHTS]
    return named or list(DEFAULT_DIMENSIONS)


def _clamp(value: float, low: float = 1.0, high: float = 10.0) -> float:
    return max(low, min(high, value))


def _jitter(persona_id: str, key: str, seed: int, spread: float) -> float:
    """Deterministic per-persona noise in [-spread, +spread]."""
    digest = hashlib.sha256(f"{seed}:{persona_id}:{key}".encode()).digest()
    unit = int.from_bytes(digest[:4], "big") / 0xFFFFFFFF  # 0..1
    return (unit * 2 - 1) * spread


# ---------------------------------------------------------------- stage 1 --


def analyse_material(state: GlobalState, material: str, trace: list) -> dict:
    """Ground the whole simulation in what the material actually says."""
    request = log_event(state, make_envelope(
        "agent_persona_foundry", "agent_script_analyst", "screen_film",
        {"material_chars": len(material), "title_id": state.project_id},
    ))
    prompt = (
        "Analyse this film material for audience research.\n\n"
        f"--- MATERIAL START ---\n{material[:config.SCRIPT_ANALYSIS_MAX_CHARS]}\n--- MATERIAL END ---"
    )
    analysis, meta = llm.generate_json_traced(
        prompt, tier="pro", system=P.ANALYSIS_SYSTEM, mock=P.MOCK_ANALYSIS
    )
    trace.append({"stage": "analyse_material", **meta})
    log_event(state, make_reply(request, "agent_script_analyst", "screen_film", {
        "genre": analysis.get("genre"),
        "themes": analysis.get("themes", [])[:5],
        "content_flags": len(analysis.get("content_flags", [])),
        "source": meta.get("source"),
    }))
    return analysis


# ---------------------------------------------------------------- stage 3 --


def _describe_cohort(cohort: dict) -> dict:
    """What the model is told about a cohort."""
    return {
        "cohort_id": cohort["cohort_id"], "size": cohort["size"],
        "age_band": cohort["age_band_name"], "markets": cohort["markets"][:4],
        "market_region": cohort["market_bloc_name"],
        "already_watches_this_genre": cohort["genre_affinity"] == "genre_fan",
        "common_genre_tastes": cohort["common_genres"],
        "taste_mix": cohort["taste_mix"], "pacing_tolerance_mix": cohort["pacing_mix"],
    }


def elicit_cohorts(
    cohorts: list[dict],
    *,
    brief: str,
    system: str,
    offline: Callable[[dict], dict],
    trace: list,
    stage: str,
    clean: Callable[[dict, dict], dict] = lambda verdict, cohort: verdict,
) -> tuple[dict[str, dict], int, int]:
    """Ask the model for one verdict per cohort, COHORTS_PER_CALL cohorts to a
    call, with the calls running concurrently.

    brief    what every call is told about the film, above the cohorts
    offline  the verdict a cohort gets with no model, or when the reply fails
             or leaves it out (then marked `_degraded`), so no persona is dropped
    clean    checks a live verdict against the cohort before it is used

    Returns (verdict by cohort id, live batches, batches).
    """
    batches = [cohorts[i:i + COHORTS_PER_CALL] for i in range(0, len(cohorts), COHORTS_PER_CALL)]

    def run_batch(batch: list[dict]):
        prompt = (
            f"{brief}\n\n"
            f"AUDIENCE COHORTS:\n{json.dumps([_describe_cohort(c) for c in batch], ensure_ascii=False)}\n\n"
            "Give each cohort its own distinct verdict."
        )
        return llm.generate_json_traced(
            prompt, tier="flash", system=system,
            mock={"cohorts": [{"cohort_id": c["cohort_id"], **offline(c)} for c in batch]},
        )

    results = llm.map_concurrent(batches, run_batch)

    verdicts: dict[str, dict] = {}
    answered: list[dict] = []  # one batch's trace per batch, in order; {} if it raised
    # Why any cohort ended up on its offline verdict. Without this a degraded
    # stage says only that something went wrong, and a spent quota, a refused
    # request and a reply that skipped a cohort all need different fixes.
    problems: list[str] = []
    skipped: list[dict] = []  # cohorts a live reply left out
    for number, (batch, result) in enumerate(zip(batches, results), 1):
        if isinstance(result, Exception):
            trace.append({"stage": stage, "live": False, "source": "error", "error": str(result)[:200]})
            problems.append(f"batch {number}: {type(result).__name__}: {result}"[:200])
            # a failed batch still needs verdicts, or those personas vanish
            for c in batch:
                verdicts[c["cohort_id"]] = {**offline(c), "_degraded": True}
            answered.append({})
            continue
        payload, meta = result
        answered.append(meta)
        if not llm.is_live(meta) and config.has_llm():
            problems.append(
                f"batch {number}: no model answered: "
                f"{meta.get('error') or meta.get('reason') or 'unknown'}"[:200])
        rows = payload.get("cohorts") if isinstance(payload, dict) else None
        by_id = {c.get("cohort_id"): c for c in (rows if isinstance(rows, list) else []) if isinstance(c, dict)}
        missing = [c["cohort_id"] for c in batch if c["cohort_id"] not in by_id]
        if missing and llm.is_live(meta):
            problems.append(
                f"batch {number}: reply left out {missing}; it answered for "
                f"{sorted(str(key) for key in by_id)}"[:200])
            skipped += [c for c in batch if c["cohort_id"] in missing]
        for c in batch:
            found = by_id.get(c["cohort_id"])
            verdicts[c["cohort_id"]] = clean(found, c) if found else {**offline(c), "_degraded": True}

    # A model that did answer sometimes answers for one cohort of the five and
    # stops. Those cohorts are asked for once more, on their own: the reply was
    # live, so the model is there to ask, and leaving them on sample output
    # would mix the mock's opinion into a panel that reports itself as screened.
    # Once, not until it works — like every other loop here, it has a cap.
    reasked = [skipped[i:i + COHORTS_PER_CALL] for i in range(0, len(skipped), COHORTS_PER_CALL)]
    if reasked:
        for batch, result in zip(reasked, llm.map_concurrent(reasked, run_batch)):
            if isinstance(result, Exception) or not llm.is_live(result[1]):
                continue
            payload = result[0]
            rows = payload.get("cohorts") if isinstance(payload, dict) else None
            by_id = {c.get("cohort_id"): c for c in (rows if isinstance(rows, list) else []) if isinstance(c, dict)}
            for c in batch:
                if c["cohort_id"] in by_id:
                    verdicts[c["cohort_id"]] = clean(by_id[c["cohort_id"]], c)
        still = [c["cohort_id"] for c in skipped if verdicts[c["cohort_id"]].get("_degraded")]
        problems.append(
            f"asked again for {len(skipped)} skipped cohort(s): "
            + (f"{still} still on sample output" if still else "all answered")
        )

    live = sum(1 for meta in answered if llm.is_live(meta))
    all_live = bool(batches) and live == len(batches)
    providers = sorted({meta.get("provider") for meta in answered if llm.is_live(meta)})
    trace.append({
        "stage": stage, "batches": len(batches),
        # A partly-live stage is not a live stage: part of its numbers are sample
        # output, and rounding that up to "live" is the one thing a run must
        # never do. `source` is the label for a reader — which provider answered,
        # "mixed" when only some batches did or more than one provider served.
        "live": all_live,
        "source": providers[0] if all_live and len(providers) == 1 else ("mixed" if live else llm.MOCK),
        "live_batches": live,
        "model": next((meta.get("model") for meta in answered if meta), None),
        **({"reasked_batches": len(reasked)} if reasked else {}),
        **({"problems": problems[:8]} if problems else {}),
    })
    return verdicts, live, len(batches)


def simulate_cohorts(
    state: GlobalState, analysis: dict, cohorts: list[dict], trace: list
) -> dict[str, dict]:
    """One batched LLM call per group of cohorts; each cohort gets its own voice."""
    dimensions = evaluable_dimensions(analysis)

    material_summary = json.dumps({
        "genre": analysis.get("genre"), "logline": analysis.get("logline"),
        "tone": analysis.get("tone"), "setting": analysis.get("setting"),
        "pacing_read": analysis.get("pacing_read"), "themes": analysis.get("themes"),
        "main_characters": analysis.get("main_characters"),
        "major_conflicts": analysis.get("major_conflicts"),
        "content_flags": analysis.get("content_flags"),
        "potentially_polarizing": analysis.get("potentially_polarizing"),
        "material_quality": analysis.get("material_quality"),
    }, ensure_ascii=False)

    request = log_event(state, make_envelope(
        "agent_aggregation", "agent_viewer", "screen_film",
        {"cohorts": len(cohorts), "batches": -(-len(cohorts) // COHORTS_PER_CALL),
         "panel_size": sum(c["size"] for c in cohorts)},
    ))
    verdicts, live, batches = elicit_cohorts(
        cohorts,
        brief=f"FILM MATERIAL ANALYSIS:\n{material_summary}\n\nSCORE ONLY THESE DIMENSIONS: {dimensions}",
        system=P.COHORT_SYSTEM,
        offline=lambda cohort: dict(P.MOCK_COHORT_VERDICT),
        trace=trace, stage="simulate_cohorts",
    )
    log_event(state, make_reply(request, "agent_viewer", "screen_film", {
        "cohorts_scored": len(verdicts), "batches": batches, "live_batches": live,
    }))
    return verdicts


# --------------------------------------------------- scene-by-scene screening --
# Phase V of the pipeline screens the cut scene by scene with the same panel
# and cohorts. The model scores every scene once per cohort; each viewer's
# scene scores are then derived from their cohort's, moved by the traits that
# vary inside it, like `derive_individuals` does for the dimensions.

TALKY_TAGS = {"dialogue", "exposition"}
ACTION_TAGS = {"action", "finale", "chase", "fight"}
# Scene tags that touch a content-sensitivity axis (core/audience/personas.py).
SENSITIVE_TAGS = {
    "violence": "violence", "gore": "violence",
    "sexual_content": "sexual_content", "sex": "sexual_content", "nudity": "sexual_content",
    "strong_language": "strong_language", "profanity": "strong_language",
    "religious_reference": "religious_political", "political_reference": "religious_political",
}
PACING_ON_TALKY = {"low": -0.6, "medium": 0.0, "high": 0.3}
STORY_ON_TALKY = {"character-driven": 0.3, "plot-driven": -0.2, "balanced": 0.0}
STORY_ON_ACTION = {"plot-driven": 0.4, "character-driven": -0.2, "balanced": 0.0}
HARSHNESS = {"high": -0.25, "medium": 0.0, "low": 0.2}  # frequent viewers grade harder
AVERSE_PENALTY = 0.8


def screening_scenes(scenes: list[dict]) -> list[dict]:
    """The part of each scene a screening prompt needs."""
    return [
        {"scene_id": s["scene_id"], "title": s.get("title", ""), "summary": s.get("summary", ""),
         "tags": list(s.get("tags") or [])}
        for s in scenes
    ]


def screen_scenes(
    film: dict, scenes: list[dict], cohorts: list[dict], trace: list
) -> tuple[dict[str, dict], int, int]:
    """Every cohort's score for every scene. Returns (verdicts, live batches, batches)."""
    listed = screening_scenes(scenes)
    ids = [s["scene_id"] for s in listed]

    def clean(verdict: dict, cohort: dict) -> dict:
        # A live verdict keeps the scores it gave; a scene it skipped or scored
        # with something that is not a number takes the offline score.
        offline = P.mock_scene_verdict(cohort, listed)
        given = verdict.get("scene_scores") if isinstance(verdict.get("scene_scores"), dict) else {}
        scores, filled = {}, 0
        for scene_id in ids:
            value = llm_output.number(given.get(scene_id), float("nan"))
            if value != value:  # nan: missing or not a number
                value, filled = offline["scene_scores"][scene_id], filled + 1
            scores[scene_id] = round(_clamp(value), 2)
        out = {
            "scene_scores": scores,
            "would_recommend_rate": llm_output.number(
                verdict.get("would_recommend_rate"), offline["would_recommend_rate"], 0, 1),
            "one_line_reaction": llm_output.text(verdict.get("one_line_reaction"), offline["one_line_reaction"], 200),
        }
        if filled:
            out["_degraded"] = True
        return out

    return elicit_cohorts(
        cohorts,
        brief=(f"FILM:\n{json.dumps(film, ensure_ascii=False)}\n\n"
               f"SCENES, IN ORDER:\n{json.dumps(listed, ensure_ascii=False)}"),
        system=P.SCENE_SCREENING_SYSTEM,
        offline=lambda cohort: P.mock_scene_verdict(cohort, listed),
        clean=clean, trace=trace, stage="screen_scenes",
    )


def derive_scene_responses(
    personas_list: list[dict], cohorts: list[dict], verdicts: dict[str, dict],
    scenes: list[dict], seed: int,
) -> list[dict]:
    """One viewer's scene scores, overall and recommendation per persona."""
    cohort_of = {pid: c for c in cohorts for pid in c["member_ids"]}
    responses = []
    for persona in personas_list:
        pid = persona["persona_id"]
        cohort = cohort_of[pid]
        verdict = verdicts.get(cohort["cohort_id"]) or {}
        base = verdict.get("scene_scores") or {}
        mood = _jitter(pid, "mood", seed, 0.9) + HARSHNESS.get(persona["viewing_frequency"], 0.0)
        scores: dict[str, float] = {}
        for scene in scenes:
            scene_id = scene["scene_id"]
            tags = set(scene.get("tags") or [])
            value = float(base.get(scene_id, 6.5)) + mood
            if tags & TALKY_TAGS:
                value += PACING_ON_TALKY.get(persona["pacing_tolerance"], 0.0)
                value += STORY_ON_TALKY.get(persona["story_preference"], 0.0)
            if tags & ACTION_TAGS:
                value += STORY_ON_ACTION.get(persona["story_preference"], 0.0)
            for tag in tags:
                axis = SENSITIVE_TAGS.get(tag)
                if axis and persona["content_sensitivity"].get(axis) == "averse":
                    value -= AVERSE_PENALTY
            value += _jitter(pid, f"scene:{scene_id}", seed, 0.5)
            scores[scene_id] = round(_clamp(value), 2)
        overall = round(statistics.fmean(scores.values()), 2) if scores else 0.0
        rate = float(verdict.get("would_recommend_rate", 0.5) or 0.5)
        draw = _jitter(pid, "recommend", seed, 0.5) + 0.5
        responses.append({
            "persona_id": pid,
            "cohort_id": cohort["cohort_id"],
            "scene_scores": scores,
            "overall_score": overall,
            "would_recommend": draw < _clamp(rate + (overall - 6.0) / 8.0, 0.02, 0.98),
            "sentiment": "positive" if overall >= 6.5 else ("mixed" if overall >= 5.5 else "negative"),
            "drop_off_scene": min(scores, key=scores.get) if scores else "",
        })
    return responses


# ---------------------------------------------------------------- stage 4 --


def derive_individuals(
    personas_list: list[dict], cohorts: list[dict], verdicts: dict[str, dict],
    dimensions: list[str], analysis: dict, seed: int,
) -> list[dict]:
    """Expand cohort verdicts into one response per persona.

    The adjustments below are the mechanism that makes 500 people 500 people.
    Each is a stated, auditable rule keyed to a trait the cohort did NOT encode,
    so two members of the same cohort diverge for a reason you can point at.
    """
    cohort_of = {pid: c for c in cohorts for pid in c["member_ids"]}
    flagged = {f.get("type"): f.get("level") for f in analysis.get("content_flags", [])}
    strong_flags = {t for t, lvl in flagged.items() if lvl in ("moderate", "strong")}

    responses = []
    for persona in personas_list:
        cohort = cohort_of[persona["persona_id"]]
        verdict = verdicts.get(cohort["cohort_id"], P.MOCK_COHORT_VERDICT)
        base = verdict.get("dimension_scores", {}) or {}

        scores: dict[str, float] = {}
        for dim in dimensions:
            value = float(base.get(dim, 6.5) or 6.5)

            if dim == "pacing":
                value += {"low": -1.6, "medium": 0.0, "high": 1.0}[persona["pacing_tolerance"]]
                if analysis.get("pacing_read", "").lower().startswith("deliberate"):
                    value += -0.5 if persona["pacing_tolerance"] == "low" else 0.2
            if dim == "characters" and persona["story_preference"] == "character-driven":
                value += 0.7
            if dim == "characters" and persona["story_preference"] == "plot-driven":
                value -= 0.4
            if dim == "story" and persona["story_preference"] == "plot-driven":
                value += 0.5
            if dim == "originality":
                value += {"low": -0.7, "medium": 0.0, "high": 0.9}[persona["experimental_openness"]]
                value += {"none": 0.4, "some": 0.0, "high": -0.6}[persona["prior_familiarity_with_similar"]]
            if dim == "entertainment":
                value += {"mainstream": 0.4, "balanced": 0.0, "niche": -0.3}[persona["taste_profile"]]
            if dim == "genre_satisfaction":
                value += {"low": -0.3, "medium": 0.0, "high": 0.5}[persona["genre_familiarity"]]

            value += _jitter(persona["persona_id"], dim, seed, 0.55)
            scores[dim] = round(_clamp(value), 2)

        # Content the viewer is averse to drags the whole experience down.
        penalty = 0.0
        for flag in strong_flags:
            axis = {
                "violence": "violence", "sexual_content": "sexual_content",
                "strong_language": "strong_language", "religious_reference": "religious_political",
                "political_reference": "religious_political",
            }.get(flag)
            if axis and persona["content_sensitivity"].get(axis) == "averse":
                penalty += 0.55

        weights = {d: DIMENSION_WEIGHTS.get(d, 0.1) for d in dimensions}
        total_weight = sum(weights.values()) or 1.0
        overall = sum(scores[d] * weights[d] for d in dimensions) / total_weight - penalty
        # Frequent viewers grade a little harder; occasional viewers a little softer.
        overall += {"high": -0.25, "medium": 0.0, "low": 0.2}[persona["viewing_frequency"]]
        overall = round(_clamp(overall), 2)

        watch_rate = float(verdict.get("would_watch_rate", 0.6) or 0.6)
        rec_rate = float(verdict.get("would_recommend_rate", 0.5) or 0.5)
        finish_rate = float(verdict.get("would_finish_rate", 0.75) or 0.75)
        # Convert cohort propensities into per-person decisions using the
        # person's own overall score and a stable pseudo-random draw.
        draw = (_jitter(persona["persona_id"], "decide", seed, 0.5) + 0.5)
        lift = (overall - 6.0) / 8.0
        responses.append({
            "persona_id": persona["persona_id"],
            "cohort_id": cohort["cohort_id"],
            "dimension_scores": scores,
            "overall_score": overall,
            "would_watch": draw < _clamp(watch_rate + lift, 0.02, 0.98),
            "would_recommend": draw < _clamp(rec_rate + lift, 0.02, 0.98),
            "would_finish": draw < _clamp(finish_rate + lift, 0.02, 0.99),
            "preferred_venue": persona["viewing_context"]
            if persona["viewing_context"] != "both" else verdict.get("preferred_venue", "streaming"),
            "sentiment": "positive" if overall >= 7.0 else ("mixed" if overall >= 5.5 else "negative"),
            "content_penalty": round(penalty, 2),
        })
    return responses


# ---------------------------------------------------------------- stage 5 --


# Human-readable prefix so a segment name is never ambiguous out of context
# ("low" alone could be pacing tolerance or viewing frequency).
SEGMENT_LABELS = {
    "age_group": "Age", "market_name": "Market", "viewing_frequency": "Watches films",
    "taste_profile": "Taste", "pacing_tolerance": "Tolerance for slow pacing",
    "viewing_context": "Watches via", "genre_affinity": "Genre",
}


def _segment(responses: list[dict], personas_by_id: dict, field: str, label_fn=None,
             dimension: str = "") -> list[dict]:
    buckets: dict[str, list[float]] = {}
    extras: dict[str, list[dict]] = {}
    for r in responses:
        persona = personas_by_id[r["persona_id"]]
        key = label_fn(persona) if label_fn else persona[field]
        buckets.setdefault(str(key), []).append(r["overall_score"])
        extras.setdefault(str(key), []).append(r)
    prefix = SEGMENT_LABELS.get(dimension or field, "")
    out = []
    for key, scores in buckets.items():
        rows = extras[key]
        out.append({
            "segment": key,
            "dimension": dimension or field,
            "label": f"{prefix}: {key}" if prefix and dimension not in ("genre_affinity",) else key,
            "n": len(scores),
            "mean_score": round(statistics.fmean(scores), 2),
            "would_watch_pct": round(100 * sum(r["would_watch"] for r in rows) / len(rows), 1),
            "would_recommend_pct": round(100 * sum(r["would_recommend"] for r in rows) / len(rows), 1),
            "spread": round(statistics.pstdev(scores), 2) if len(scores) > 1 else 0.0,
        })
    return sorted(out, key=lambda s: -s["mean_score"])


def aggregate(
    state: GlobalState, personas_list: list[dict], cohorts: list[dict],
    verdicts: dict[str, dict], responses: list[dict], dimensions: list[str],
) -> dict:
    personas_by_id = {p["persona_id"]: p for p in personas_list}
    overall_scores = [r["overall_score"] for r in responses]
    n = len(responses)

    histogram = {str(b): 0 for b in range(1, 11)}
    for score in overall_scores:
        histogram[str(max(1, min(10, int(round(score)))))] += 1

    dimension_means = {
        d: round(statistics.fmean([r["dimension_scores"][d] for r in responses]), 2)
        for d in dimensions
    }

    # Polarization: dimensions and cohorts where the panel genuinely splits.
    dimension_spread = {
        d: round(statistics.pstdev([r["dimension_scores"][d] for r in responses]), 2)
        for d in dimensions
    }
    cohort_by_id = {c["cohort_id"]: c for c in cohorts}
    cohort_rows = []
    for cid, cohort in cohort_by_id.items():
        rows = [r for r in responses if r["cohort_id"] == cid]
        if not rows:
            continue
        scores = [r["overall_score"] for r in rows]
        cohort_rows.append({
            "cohort_id": cid, "n": len(rows),
            "label": f"{cohort['age_band_name']} · {cohort['market_bloc_name']} · "
                     f"{'genre fans' if cohort['genre_affinity'] == 'genre_fan' else 'outside genre'}",
            "mean_score": round(statistics.fmean(scores), 2),
            "spread": round(statistics.pstdev(scores), 2) if len(scores) > 1 else 0.0,
            "would_watch_pct": round(100 * sum(r["would_watch"] for r in rows) / len(rows), 1),
            "reaction": (verdicts.get(cid) or {}).get("one_line_reaction", ""),
        })
    cohort_rows.sort(key=lambda c: -c["mean_score"])

    # Qualitative themes, weighted by how many people each cohort represents.
    def tally(field: str) -> list[dict]:
        counts: dict[str, int] = {}
        for cid, verdict in verdicts.items():
            weight = cohort_by_id.get(cid, {}).get("size", 0)
            for item in (verdict.get(field) or [])[:6]:
                if isinstance(item, str) and item.strip():
                    counts[item.strip()] = counts.get(item.strip(), 0) + weight
        return [
            {"point": k, "viewers": v, "share_pct": round(100 * v / max(1, n), 1)}
            for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:6]
        ]

    report = {
        "panel_size": n,
        "overall_score": round(statistics.fmean(overall_scores), 2),
        "median_score": round(statistics.median(overall_scores), 2),
        "score_spread": round(statistics.pstdev(overall_scores), 2),
        "would_watch_pct": round(100 * sum(r["would_watch"] for r in responses) / n, 1),
        "would_recommend_pct": round(100 * sum(r["would_recommend"] for r in responses) / n, 1),
        "would_finish_pct": round(100 * sum(r["would_finish"] for r in responses) / n, 1),
        "sentiment_split": {
            s: round(100 * sum(1 for r in responses if r["sentiment"] == s) / n, 1)
            for s in ("positive", "mixed", "negative")
        },
        "rating_histogram": histogram,
        "dimension_means": dimension_means,
        "dimension_spread": dimension_spread,
        "segments": {
            "age_group": _segment(responses, personas_by_id, "age_group", dimension="age_group"),
            "market": _segment(responses, personas_by_id, "market_name", dimension="market_name"),
            "genre_affinity": _segment(responses, personas_by_id, None,
                                       lambda p: "Genre enthusiasts" if p["matches_film_genre"] else "Outside the genre",
                                       dimension="genre_affinity"),
            "viewing_frequency": _segment(responses, personas_by_id, "viewing_frequency", dimension="viewing_frequency"),
            "taste_profile": _segment(responses, personas_by_id, "taste_profile", dimension="taste_profile"),
            "pacing_tolerance": _segment(responses, personas_by_id, "pacing_tolerance", dimension="pacing_tolerance"),
            "viewing_context": _segment(responses, personas_by_id, "viewing_context", dimension="viewing_context"),
        },
        "cohorts": cohort_rows,
        "strongest_segments": [],
        "weakest_segments": [],
        "liked": tally("liked"),
        "disliked": tally("disliked"),
        "polarizing": tally("polarizing_within_cohort"),
        "most_divisive_dimensions": sorted(
            [{"dimension": d, "spread": s, "mean": dimension_means[d]} for d, s in dimension_spread.items()],
            key=lambda x: -x["spread"],
        )[:3],
    }

    # Strongest / weakest are read off the computed segments, never invented.
    ranked = [s for group in report["segments"].values() for s in group if s["n"] >= max(8, n * 0.02)]
    ranked.sort(key=lambda s: -s["mean_score"])
    report["strongest_segments"] = ranked[:3]
    report["weakest_segments"] = list(reversed(ranked[-3:]))

    log_event(state, broadcast("agent_aggregation", "simulation_verdict_update", {
        "panel_size": n,
        "overall_score": report["overall_score"],
        "would_watch_pct": report["would_watch_pct"],
        "strongest": report["strongest_segments"][0]["segment"] if report["strongest_segments"] else None,
        "weakest": report["weakest_segments"][0]["segment"] if report["weakest_segments"] else None,
    }))
    return report


# ---------------------------------------------------------------- stage 6 --


def cultural_scan(
    state: GlobalState, analysis: dict, markets: list[str], trace: list
) -> dict:
    """Per-market risk review. Web-grounded only when Tavily is configured."""
    if not markets:
        return {"markets": [], "research_enabled": tavily_client.enabled(), "sources": []}

    market_names = [panel_lib.MARKETS.get(m, {}).get("name", m) for m in markets]
    request = log_event(state, make_envelope(
        "agent_localization", "agent_pr_risk", "verify_regional_compliance",
        {"markets": markets, "research_enabled": tavily_client.enabled()},
    ))

    research: list[dict] = []
    if tavily_client.enabled():
        genre_hint = " ".join(analysis.get("genre", [])[:2])
        found = llm.map_concurrent(
            market_names, lambda name: tavily_client.research_market(name, genre_hint), max_workers=3
        )
        for name, result in zip(market_names, found):
            if isinstance(result, Exception) or not result.get("results"):
                continue
            research.append({"market": name, "results": result["results"]})

    research_block = (
        f"\n\nRESEARCH NOTES (externally fetched, cite these for `researched` findings):\n"
        f"{json.dumps(research, ensure_ascii=False)[:8000]}"
        if research else
        "\n\nNo external research was available. Every finding must be marked "
        "basis=\"ai_interpretation\"."
    )

    prompt = (
        "MATERIAL ANALYSIS:\n"
        f"{json.dumps({k: analysis.get(k) for k in ('genre', 'logline', 'themes', 'content_flags', 'potentially_polarizing', 'main_characters')}, ensure_ascii=False)}\n\n"
        f"TARGET MARKETS: {market_names}"
        f"{research_block}"
    )
    payload, meta = llm.generate_json_traced(
        prompt, tier="pro", system=P.SENSITIVITY_SYSTEM, mock=P.MOCK_SENSITIVITY
    )
    trace.append({"stage": "cultural_scan", **meta, "research_enabled": tavily_client.enabled()})

    findings = payload.get("markets", []) if isinstance(payload, dict) else []
    counts = {"HIGH": 0, "MEDIUM": 0, "LOW": 0}
    for market in findings:
        for finding in market.get("findings", []):
            counts[finding.get("severity", "LOW")] = counts.get(finding.get("severity", "LOW"), 0) + 1

    log_event(state, make_reply(request, "agent_pr_risk", "compliance_result", {
        "markets_reviewed": len(findings), "severity_counts": counts,
        "research_enabled": tavily_client.enabled(),
    }))
    return {
        "markets": findings,
        "severity_counts": counts,
        "research_enabled": tavily_client.enabled(),
        "sources": [
            {"market": r["market"], "url": item["url"], "title": item["title"]}
            for r in research for item in r["results"]
        ],
    }


# ---------------------------------------------------------------- stage 7 --


def pr_recommendations(state: GlobalState, report: dict, sensitivity: dict, trace: list) -> dict:
    request = log_event(state, make_envelope(
        "agent_aggregation", "agent_campaign_strategist", "request_audience_insights",
        {"panel_size": report["panel_size"], "overall_score": report["overall_score"]},
    ))
    prompt = (
        "SIMULATED PANEL RESULTS:\n"
        f"{json.dumps({k: report[k] for k in ('panel_size', 'overall_score', 'would_watch_pct', 'would_recommend_pct', 'sentiment_split', 'dimension_means', 'strongest_segments', 'weakest_segments', 'liked', 'disliked', 'polarizing', 'most_divisive_dimensions')}, ensure_ascii=False)}\n\n"
        "MARKET RISK FINDINGS:\n"
        f"{json.dumps(sensitivity.get('markets', []), ensure_ascii=False)[:6000]}"
    )
    payload, meta = llm.generate_json_traced(
        prompt, tier="pro", system=P.PR_SYSTEM, mock=P.MOCK_PR
    )
    trace.append({"stage": "pr_recommendations", **meta})
    log_event(state, make_reply(request, "agent_campaign_strategist", "campaign_plan_ready", {
        "positioning": payload.get("positioning", "")[:120], "source": meta.get("source"),
    }))
    return payload


# ------------------------------------------------------------ orchestration --


def run_simulation(
    state: GlobalState,
    material: str,
    *,
    panel_size: int = 500,
    seed: int = 20260902,
    markets: Optional[list[str]] = None,
    distribution: Optional[dict] = None,
    on_stage: Optional[Callable[[str, str, dict], None]] = None,
) -> dict:
    """Run every stage and return the finished simulation payload.

    `on_stage(stage_name, status, detail)` is called as each stage starts and
    finishes so the dashboard can show real progress, not a fake spinner.
    """
    trace: list[dict] = []
    markets = markets or []

    def stage(name: str, status: str, **detail):
        if on_stage:
            on_stage(name, status, detail)

    stage("analyse_material", "running")
    analysis = analyse_material(state, material, trace)
    stage("analyse_material", "complete",
          genres=analysis.get("genre", []),
          completeness=(analysis.get("material_quality") or {}).get("completeness"))

    stage("build_panel", "running")
    panel, resolved_dist = panel_lib.build_panel(
        size=panel_size, seed=seed, distribution=distribution,
        film_genres=analysis.get("genre", []),
    )
    cohorts = panel_lib.build_cohorts(panel)
    stage("build_panel", "complete", personas=len(panel), cohorts=len(cohorts))

    stage("simulate_cohorts", "running", cohorts=len(cohorts))
    verdicts = simulate_cohorts(state, analysis, cohorts, trace)
    stage("simulate_cohorts", "complete", cohorts_scored=len(verdicts))

    dimensions = evaluable_dimensions(analysis)

    stage("derive_individuals", "running")
    responses = derive_individuals(panel, cohorts, verdicts, dimensions, analysis, seed)
    stage("derive_individuals", "complete", responses=len(responses))

    stage("aggregate", "running")
    report = aggregate(state, panel, cohorts, verdicts, responses, dimensions)
    stage("aggregate", "complete", overall_score=report["overall_score"])

    stage("cultural_scan", "running", markets=len(markets))
    sensitivity = cultural_scan(state, analysis, markets, trace)
    stage("cultural_scan", "complete", findings=sensitivity.get("severity_counts", {}))

    stage("pr_recommendations", "running")
    recommendations = pr_recommendations(state, report, sensitivity, trace)
    stage("pr_recommendations", "complete")

    live_stages = sum(1 for t in trace if llm.is_live(t))
    return {
        "analysis": analysis,
        "report": report,
        "sensitivity": sensitivity,
        "recommendations": recommendations,
        "dimensions": dimensions,
        "cohorts": cohorts,
        "panel": panel,
        "responses": responses,
        "distribution": resolved_dist,
        "distribution_fingerprint": panel_lib.distribution_fingerprint(resolved_dist),
        "provenance": {
            "trace": trace,
            "live_llm_stages": live_stages,
            "total_llm_stages": len(trace),
            "mode": "live" if live_stages == len(trace) and trace else ("mixed" if live_stages else "mock"),
            "models_used": sorted({t.get("model") for t in trace if t.get("model")}),
            "research_enabled": sensitivity.get("research_enabled", False),
        },
    }
