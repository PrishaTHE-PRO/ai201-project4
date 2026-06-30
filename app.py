from __future__ import annotations

import json
import os
import re
import statistics
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address


DATA_DIR = Path(os.getenv("PROVENANCE_GUARD_DATA_DIR", "data"))
AUDIT_LOG_PATH = DATA_DIR / "audit_log.jsonl"
DECISIONS_PATH = DATA_DIR / "decisions.json"

AI_LABEL = (
    "Transparency label: This post shows strong signs of AI-generated text. "
    "We are labeling it as likely AI-generated based on multiple writing signals."
)
HUMAN_LABEL = (
    "Transparency label: This post shows strong signs of human-written text. "
    "We are labeling it as likely human-written based on multiple writing signals."
)
UNCERTAIN_LABEL = (
    "Transparency label: We could not confidently determine whether this post was "
    "human-written or AI-generated. This label is uncertain and should not be treated as proof."
)


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False

    limiter = Limiter(
        key_func=get_remote_address,
        app=app,
        default_limits=[],
        storage_uri=os.getenv("RATELIMIT_STORAGE_URI", "memory://"),
    )

    @app.get("/health")
    def health() -> tuple[dict[str, str], int]:
        return {"status": "ok"}, 200

    @app.post("/submit")
    @limiter.limit("10 per minute;100 per day")
    def submit() -> tuple[Any, int]:
        payload = request.get_json(silent=True) or {}
        text = str(payload.get("text", "")).strip()
        creator_id = str(payload.get("creator_id", "anonymous")).strip() or "anonymous"

        if len(text) < 40:
            return jsonify({"error": "text must be at least 40 characters long"}), 400

        decision = classify_text(text)
        content_id = str(uuid.uuid4())
        now = utc_now()
        response = {
            "content_id": content_id,
            "creator_id": creator_id,
            "status": "classified",
            "appeal_filed": False,
            "attribution": decision["attribution"],
            "confidence": decision["confidence"],
            "ai_probability": decision["ai_probability"],
            "label": decision["label"],
            "signals": decision["signals"],
            "created_at": now,
        }
        decisions = load_decisions()
        decisions[content_id] = response
        save_decisions(decisions)

        append_audit(
            {
                "event_type": "classification",
                "timestamp": now,
                "content_id": content_id,
                "creator_id": creator_id,
                "status": "classified",
                "appeal_filed": False,
                "attribution": decision["attribution"],
                "confidence": decision["confidence"],
                "ai_probability": decision["ai_probability"],
                "sentence_burstiness_score": decision["signals"]["sentence_burstiness"]["ai_score"],
                "lexical_repetition_score": decision["signals"]["lexical_repetition"]["ai_score"],
                "signals": decision["signals"],
                "label": decision["label"],
            }
        )
        return jsonify(response), 201

    @app.post("/appeal")
    def appeal() -> tuple[Any, int]:
        payload = request.get_json(silent=True) or {}
        content_id = str(payload.get("content_id", "")).strip()
        creator_reasoning = str(payload.get("creator_reasoning", "")).strip()

        if not content_id:
            return jsonify({"error": "content_id is required"}), 400
        if len(creator_reasoning) < 20:
            return jsonify({"error": "creator_reasoning must be at least 20 characters long"}), 400

        decisions = load_decisions()
        original = decisions.get(content_id)
        if original is None:
            return jsonify({"error": "content_id was not found"}), 404

        now = utc_now()
        original["status"] = "under_review"
        original["appeal_filed"] = True
        original["appeal"] = {
            "appeal_reasoning": creator_reasoning,
            "submitted_at": now,
        }
        decisions[content_id] = original
        save_decisions(decisions)

        event = {
            "event_type": "appeal",
            "timestamp": now,
            "content_id": content_id,
            "creator_id": original.get("creator_id", "anonymous"),
            "status": "under_review",
            "appeal_filed": True,
            "appeal_reasoning": creator_reasoning,
            "original_decision": {
                "attribution": original["attribution"],
                "confidence": original["confidence"],
                "ai_probability": original["ai_probability"],
                "sentence_burstiness_score": original["signals"]["sentence_burstiness"]["ai_score"],
                "lexical_repetition_score": original["signals"]["lexical_repetition"]["ai_score"],
                "signals": original["signals"],
                "label": original["label"],
            },
        }
        append_audit(event)
        return jsonify({"message": "Appeal received", **event}), 201

    @app.get("/log")
    def get_log() -> tuple[Any, int]:
        return jsonify({"entries": read_audit_log()}), 200

    return app


def classify_text(text: str) -> dict[str, Any]:
    signals = {
        "sentence_burstiness": sentence_burstiness_signal(text),
        "lexical_repetition": lexical_repetition_signal(text),
    }
    ai_probability = round(
        (signals["sentence_burstiness"]["ai_score"] + signals["lexical_repetition"]["ai_score"])
        / 2,
        3,
    )

    attribution, confidence, label = label_for_score(ai_probability)

    return {
        "attribution": attribution,
        "confidence": confidence,
        "ai_probability": ai_probability,
        "label": label,
        "signals": signals,
    }


def label_for_score(ai_probability: float) -> tuple[str, float, str]:
    if ai_probability >= 0.75:
        return "likely_ai", ai_probability, AI_LABEL
    if ai_probability <= 0.25:
        return "likely_human", round(1 - ai_probability, 3), HUMAN_LABEL
    return "uncertain", round(max(ai_probability, 1 - ai_probability), 3), UNCERTAIN_LABEL


def sentence_burstiness_signal(text: str) -> dict[str, Any]:
    sentences = split_sentences(text)
    lengths = [len(tokenize(sentence)) for sentence in sentences if tokenize(sentence)]
    if len(lengths) < 2:
        variation = 0.0
    else:
        mean_length = statistics.mean(lengths)
        variation = statistics.pstdev(lengths) / mean_length if mean_length else 0.0

    ai_score = clamp(1 - (variation / 0.9))
    return {
        "description": "Measures how much sentence length varies across the submission.",
        "value": round(variation, 3),
        "ai_score": round(ai_score, 3),
        "interpretation": "Lower variation can suggest smoother, more uniform generated text.",
    }


def lexical_repetition_signal(text: str) -> dict[str, Any]:
    lowered = text.lower()
    words = [word for word in tokenize(text) if len(word) > 3]
    if not words:
        repetition_ratio = 0.0
    else:
        repetition_ratio = 1 - (len(set(words)) / len(words))

    formulaic_markers = [
        "transformative paradigm",
        "it is important to note",
        "equally essential",
        "ethical implications",
        "furthermore",
        "numerous",
        "stakeholders",
        "various sectors",
        "responsible deployment",
        "studies show",
        "varies widely",
    ]
    informal_markers = [
        "ok so",
        "honestly",
        "way too",
        "won't",
        "drag",
        "i've",
        "?",
    ]
    formulaic_count = sum(lowered.count(marker) for marker in formulaic_markers)
    informal_count = sum(lowered.count(marker) for marker in informal_markers)

    repetition_component = clamp(repetition_ratio / 0.45)
    formulaic_component = clamp(formulaic_count / 3)
    informal_penalty = 0.2 * clamp(informal_count / 3)
    ai_score = clamp(
        (0.05 * repetition_component)
        + (0.95 * formulaic_component)
        - informal_penalty
    )
    return {
        "description": "Measures repeated and formulaic use of meaningful words.",
        "value": round(ai_score, 3),
        "ai_score": round(ai_score, 3),
        "metrics": {
            "repetition_ratio": round(repetition_ratio, 3),
            "formulaic_marker_count": formulaic_count,
            "informal_marker_count": informal_count,
        },
        "interpretation": "Higher repetition and formulaic marker use can suggest generated text; informal markers lower this score.",
    }


def split_sentences(text: str) -> list[str]:
    return [sentence.strip() for sentence in re.split(r"[.!?]+", text) if sentence.strip()]


def tokenize(text: str) -> list[str]:
    return re.findall(r"[a-zA-Z']+", text.lower())


def clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def append_audit(event: dict[str, Any]) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with AUDIT_LOG_PATH.open("a", encoding="utf-8") as file:
        file.write(json.dumps(event) + "\n")


def load_decisions() -> dict[str, Any]:
    if not DECISIONS_PATH.exists():
        return {}
    return json.loads(DECISIONS_PATH.read_text(encoding="utf-8"))


def save_decisions(decisions: dict[str, Any]) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    DECISIONS_PATH.write_text(json.dumps(decisions, indent=2), encoding="utf-8")


def read_audit_log() -> list[dict[str, Any]]:
    if not AUDIT_LOG_PATH.exists():
        return []
    entries = []
    for line in AUDIT_LOG_PATH.read_text(encoding="utf-8").splitlines():
        if line.strip():
            entries.append(json.loads(line))
    return entries[-50:]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


app = create_app()


if __name__ == "__main__":
    app.run(debug=True)
