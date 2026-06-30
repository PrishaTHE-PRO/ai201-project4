# Provenance Guard

Provenance Guard is a Flask backend for creative platforms that want attribution context on submitted writing. A platform can send a text submission to `POST /submit`, receive an attribution result with a confidence score and transparency label, and later accept appeals from creators who believe the classification is wrong.

The goal is not to prove authorship. The system is designed to make uncertainty visible, keep an audit trail, and give creators a way to contest mistakes.

## Architecture

```text
POST /submit
  -> validate request and apply rate limit
  -> sentence burstiness signal
  -> lexical pattern signal
  -> combine signal scores into ai_probability
  -> map score to attribution, confidence, and label text
  -> save decision in data/decisions.json
  -> append classification event to data/audit_log.jsonl
  -> return structured JSON response

POST /appeal
  -> validate content_id and creator_reasoning
  -> load original decision
  -> update status to under_review
  -> append appeal event with original decision
  -> return appeal confirmation
```

The app keeps storage simple on purpose: JSON files make the audit trail easy to inspect for this project. In a real deployment I would move decisions and audit events into a database with authenticated access controls.

## Run

```bash
source .venv/bin/activate
pip install -r requirements.txt
flask --app app run
```

Run tests:

```bash
.venv/bin/python -m unittest discover -v
```

## API

### `POST /submit`

```json
{
  "creator_id": "writer-123",
  "text": "A poem, story excerpt, or blog post..."
}
```

Returns `content_id`, `attribution`, `confidence`, `ai_probability`, `label`, both signal outputs, and status.

### `POST /appeal`

```json
{
  "content_id": "paste-content-id-here",
  "creator_reasoning": "I wrote this myself from personal experience."
}
```

Updates the content status to `under_review`, records `appeal_filed: true`, and logs the creator reasoning beside the original decision.

### `GET /log`

Returns recent structured audit events:

```json
{
  "entries": []
}
```

## Detection Signals

The detector uses two transparent heuristics because a single signal would be too brittle.

**Sentence burstiness** measures variation in sentence length. Human creative writing often has uneven rhythm: fragments, long reflective sentences, and medium sentences mixed together. Generated or polished text can be more uniform. The blind spot is that formal human writing can also be smooth and even.

**Lexical pattern score** measures formulaic marker phrases, repeated meaningful words, and informal language markers. The reason is that AI-like prose often contains generic phrases such as "it is important to note" or "responsible deployment," while casual human writing often has informal markers. The blind spot is that a human writing in an academic or professional style may trigger formulaic markers.

Both signals return an `ai_score` from `0` to `1`. Higher means more AI-like for that signal.

## Confidence Scoring

The system averages the two signal scores:

```text
ai_probability = average(sentence_burstiness.ai_score, lexical_repetition.ai_score)
```

Then it maps the probability into three ranges:

| AI probability range | Attribution | Confidence |
| --- | --- | --- |
| `0.75` to `1.00` | `likely_ai` | `ai_probability` |
| `0.26` to `0.74` | `uncertain` | `max(ai_probability, 1 - ai_probability)` |
| `0.00` to `0.25` | `likely_human` | `1 - ai_probability` |

I chose wide uncertainty thresholds because false positives are costly for creators. A borderline score like `0.60` should not be presented as proof of AI generation.

Example scores from testing:

| Case | Attribution | AI probability | Confidence |
| --- | --- | ---: | ---: |
| Formulaic AI-like paragraph about AI ethics | `likely_ai` | `0.764` | `0.764` |
| Casual ramen review with informal phrasing | `likely_human` | `0.161` | `0.839` |
| Lightly edited remote-work paragraph | `uncertain` | `0.622` | `0.622` |

If this were deployed for real, I would replace the hand-tuned thresholds with calibration against a labeled evaluation set and separately measure false-positive rates for poetry, multilingual writing, and formal essays.

## Transparency Labels

| Result | Exact label text |
| --- | --- |
| High-confidence AI | "Transparency label: This post shows strong signs of AI-generated text. We are labeling it as likely AI-generated based on multiple writing signals." |
| High-confidence human | "Transparency label: This post shows strong signs of human-written text. We are labeling it as likely human-written based on multiple writing signals." |
| Uncertain | "Transparency label: We could not confidently determine whether this post was human-written or AI-generated. This label is uncertain and should not be treated as proof." |

These labels avoid saying the system has proven who wrote the text. The uncertain label is intentionally direct so readers do not treat a weak signal as an accusation.

## Appeals Workflow

Creators appeal with `content_id` and `creator_reasoning`. The system does not reclassify automatically. It updates the stored decision to `under_review`, marks `appeal_filed: true`, and logs an appeal event containing the original attribution, confidence, signals, and label.

A human reviewer would see the creator's reasoning, original confidence score, both signal scores, label text, and timestamps. This keeps the appeal tied to the evidence that produced the original decision.

## Rate Limiting

`POST /submit` is limited to **10 submissions per minute** and **100 submissions per day** per client IP.

Ten per minute is enough for a writer testing several drafts, but low enough to stop a simple script from flooding the detector. The daily cap limits longer-running abuse while still allowing normal project testing.

Rate-limit test evidence from 12 rapid requests in the same minute window:

```text
201
201
201
201
201
201
201
201
201
429
429
429
```

## Audit Log

Audit events are stored in `data/audit_log.jsonl` and returned by `GET /log`. Classification entries include:

- `timestamp`
- `content_id`
- `creator_id`
- `attribution`
- `confidence`
- `ai_probability`
- `sentence_burstiness_score`
- `lexical_repetition_score`
- full `signals`
- `label`
- `appeal_filed`
- `status`

Appeal entries include `status: "under_review"`, `appeal_reasoning`, `appeal_filed: true`, and the original classification decision.

Sample entries:

```json
{
  "entries": [
    {
      "event_type": "classification",
      "status": "classified",
      "appeal_filed": false,
      "attribution": "likely_ai",
      "confidence": 0.764,
      "ai_probability": 0.764,
      "sentence_burstiness_score": 0.579,
      "lexical_repetition_score": 0.95
    },
    {
      "event_type": "classification",
      "status": "classified",
      "appeal_filed": false,
      "attribution": "likely_human",
      "confidence": 0.839,
      "ai_probability": 0.161,
      "sentence_burstiness_score": 0.321,
      "lexical_repetition_score": 0.0
    },
    {
      "event_type": "appeal",
      "status": "under_review",
      "appeal_filed": true,
      "appeal_reasoning": "I wrote this myself from personal experience. I am a non-native English speaker and my writing style may appear more formal than typical."
    }
  ]
}
```

## Known Limitations

This system would likely misclassify some formal human writing. A polished economics essay may have even sentence lengths and professional phrasing, which pushes both signals in an AI-like direction.

It may also struggle with poetry or lyrics that intentionally repeat words. The lexical signal treats repetition as potentially formulaic, but repetition can be a human creative choice.

Multilingual or code-switched writing is another weak point because tokenization is English-focused. A real system would need language detection, language-specific signals, and a reviewed appeal process before showing labels publicly.

## Spec Reflection

The planning spec helped most by forcing the submission and appeal flows to share the same audit model. Because `content_id` appears in the submit response, decision store, audit log, and appeal request, the pieces fit together cleanly.

One implementation diverged from the original spec: the second signal started as simple lexical repetition, but testing showed that formulaic AI-like prose did not always repeat words enough to score high. I revised it into a lexical pattern score that still includes repetition but also counts formulaic phrases and informal markers.

## AI Usage

I used AI help to structure the Flask milestone work from the planning document. The AI produced the initial app shape with `POST /submit`, signal functions, and JSON audit logging. I revised the output to keep Milestone 3 scoped to one signal before adding the second signal later.

I also used AI help to reason about confidence scoring and the appeal endpoint. The generated scoring logic was checked against the thresholds in `planning.md`, and I revised the second signal after test inputs showed the first version under-scored a clearly AI-like paragraph.