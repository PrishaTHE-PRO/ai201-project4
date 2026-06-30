# Provenance Guard Planning

## Architecture

```text
Submission flow

Client
  | POST /submit {raw text, creator_id}
  v
Submission API
  | validates text length; applies 10/minute rate limit
  v
Detection Pipeline
  | raw text
  +--> Signal 1: sentence burstiness
  |       returns {value: variation, ai_score: 0-1, interpretation}
  |
  +--> Signal 2: lexical pattern score
          returns {value: combined lexical score, ai_score: 0-1, metrics, interpretation}
  |
  v
Confidence Scorer
  | averages signal ai_score values into ai_probability
  v
Transparency Labeler
  | maps score range to attribution + exact label text
  v
Audit Logger + Status Store
  | stores content decision and classification event
  v
API Response
  | content_id, attribution, confidence, label, signals
  v
Client


Appeal flow

Creator
  | POST /appeal {content_id, creator_id, reasoning}
  v
Appeals API
  | validates appeal and loads original decision
  v
Status Store
  | updates content status to "under review"
  v
Audit Logger
  | stores appeal event, reasoning, and original decision
  v
API Response
  | appeal event and under-review status
  v
Creator
```

A submitted text enters `POST /submit`, passes validation and rate limiting, then moves through two heuristic detection signals. The signal outputs are combined into a single AI probability, mapped to one of three transparency labels, saved in the status store, written to the audit log, and returned to the caller.

An appeal enters `POST /appeal` with the original `content_id` and creator reasoning. The system updates that content's status to `under review`, logs the appeal beside the original decision, and returns the appeal record that a human reviewer can inspect later.

## Detection Signals

The first implementation will use two transparent heuristic signals. Each signal returns an object with this shape:

```json
{
  "description": "What the signal measures.",
  "value": 0.42,
  "ai_score": 0.67,
  "interpretation": "Plain-English meaning of the score."
}
```

`value` is the raw measurement. `ai_score` is normalized from `0` to `1`, where `0` means the signal looks strongly human-like and `1` means the signal looks strongly AI-like.

### Signal 1: Sentence Burstiness

This signal measures how much sentence length varies across the submission.

Implementation:

- Split text into sentences using `.`, `!`, and `?`.
- Tokenize each sentence into words.
- Compute sentence length variation as `population_standard_deviation(sentence_lengths) / average_sentence_length`.
- Convert to AI score with `ai_score = clamp(1 - (variation / 0.9))`.

Output example:

```json
{
  "description": "Measures how much sentence length varies across the submission.",
  "value": 0.18,
  "ai_score": 0.8,
  "interpretation": "Lower variation can suggest smoother, more uniform generated text."
}
```

Why this signal: human creative writing often has uneven rhythm, with fragments, long reflective sentences, and medium sentences mixed together. Generated text can be smoother and more uniform, especially in explanatory writing.

Blind spot: polished human prose, school essays, and short formal posts can also have even sentence lengths. Some AI-generated writing can imitate burstiness when prompted to be poetic or informal.

### Signal 2: Lexical Pattern Score

This signal measures repeated and formulaic use of meaningful words.

Implementation:

- Tokenize words.
- Ignore words of length `3` or less to reduce noise from common function words.
- Compute `repetition_ratio = 1 - unique_meaningful_words / total_meaningful_words`.
- Count formulaic AI-boilerplate markers such as `it is important to note`, `transformative paradigm`, `ethical implications`, `stakeholders`, `various sectors`, `responsible deployment`, `studies show`, and `varies widely`.
- Count informal markers such as `ok so`, `honestly`, `way too`, contractions, and question marks.
- Compute:

```text
repetition_component = clamp(repetition_ratio / 0.45)
formulaic_component = clamp(formulaic_marker_count / 3)
informal_penalty = 0.2 * clamp(informal_marker_count / 3)
ai_score = clamp((0.05 * repetition_component) + (0.95 * formulaic_component) - informal_penalty)
```

Output example:

```json
{
  "description": "Measures repeated and formulaic use of meaningful words.",
  "value": 0.571,
  "ai_score": 0.571,
  "metrics": {
    "repetition_ratio": 0.037,
    "formulaic_marker_count": 2,
    "informal_marker_count": 1
  },
  "interpretation": "Higher repetition and formulaic marker use can suggest generated text; informal markers lower this score."
}
```

Why this signal: generated prose can overuse safe phrases and generic transition language even when it does not literally repeat many words. Human writing often has more irregular vocabulary choices and, in casual settings, more informal markers.

Blind spot: a human writer using generic professional language may still trigger formulaic markers, while a carefully edited AI passage may avoid them. Poems, songs, speeches, chants, and stylistic prose may repeat words intentionally.

## Uncertainty Representation

The system combines the signal scores into one AI probability:

```text
ai_probability = average(sentence_burstiness.ai_score, lexical_repetition.ai_score)
```

The API returns:

- `attribution`: `likely_ai`, `likely_human`, or `uncertain`
- `confidence`: how strongly the chosen label is supported
- `signals`: the raw evidence used to calculate the result

Thresholds:

| AI probability range | Attribution | Returned confidence | Label type |
| --- | --- | --- | --- |
| `0.75` to `1.00` | `likely_ai` | `ai_probability` | High-confidence AI |
| `0.26` to `0.74` | `uncertain` | `max(ai_probability, 1 - ai_probability)` | Uncertain |
| `0.00` to `0.25` | `likely_human` | `1 - ai_probability` | High-confidence human |

A confidence score of `0.6` means the system has only weak evidence leaning in one direction. Because `0.6` falls inside the uncertain band, the reader should see the uncertain label, not a strong AI or human claim. A score like `0.95` means the combined signals are far from the decision boundary and should receive a high-confidence label.

This is not a statistically calibrated detector trained on a labeled dataset. The calibration is rule-based: raw signal values are normalized into `0-1` signal scores, averaged, and mapped through wide uncertainty thresholds so borderline content is not overclaimed.

## Transparency Label Design

The API returns the exact label text that a platform would show to readers.

| Result | Exact label text |
| --- | --- |
| High-confidence AI | "Transparency label: This post shows strong signs of AI-generated text. We are labeling it as likely AI-generated based on multiple writing signals." |
| High-confidence human | "Transparency label: This post shows strong signs of human-written text. We are labeling it as likely human-written based on multiple writing signals." |
| Uncertain | "Transparency label: We could not confidently determine whether this post was human-written or AI-generated. This label is uncertain and should not be treated as proof." |

These labels avoid saying the system has proven authorship. They explain that the result comes from signals and that uncertainty should be treated differently from high-confidence results.

## Appeals Workflow

Who can appeal: a creator can appeal a decision for their own content by submitting the `content_id`, their `creator_id`, and a written explanation.

Appeal request shape:

```json
{
  "content_id": "uuid-from-submit",
  "creator_id": "writer-123",
  "reasoning": "I wrote this myself and can provide drafts, notes, or revision history."
}
```

Validation:

- `content_id` is required and must match an existing decision.
- `reasoning` is required and must be at least 20 characters.
- `creator_id` defaults to `anonymous` if omitted, but real platforms should authenticate it.

System behavior when an appeal is received:

- Load the original decision.
- Set the content status to `under review`.
- Store the appeal reasoning with the content record.
- Append an audit-log event with `event_type: "appeal"`.
- Include the original attribution, confidence, signals, and label inside the appeal event.

What a human reviewer would see:

- `content_id`
- `creator_id`
- current status: `under review`
- creator reasoning
- original attribution result
- original confidence score
- the two signal outputs
- original label text
- timestamps for classification and appeal

Automated re-classification is intentionally out of scope. The appeal workflow is meant to preserve evidence and route the case to human review.

## Anticipated Edge Cases

1. A poem with heavy repetition and short, similarly sized lines may receive a high AI score because lexical repetition is high and sentence burstiness is low. The appeal workflow matters here because repetition may be an intentional artistic choice.
2. A polished human essay or press-release-style blog post may have uniform sentence lengths and careful vocabulary reuse, causing the system to overestimate AI likelihood.
3. A prompted AI passage that intentionally uses messy rhythm, fragments, and varied vocabulary may receive a lower AI probability and land in `uncertain` or `likely_human`.
4. Very short submissions do not provide enough evidence for meaningful statistics. The API should reject text under 40 characters rather than produce a misleading score.
5. Multilingual or code-switched writing may tokenize poorly because the first implementation uses a simple English-focused word regex.

## API Surface

### `POST /submit`

Accepts:

```json
{
  "creator_id": "writer-123",
  "text": "Text to analyze..."
}
```

Returns:

```json
{
  "content_id": "uuid",
  "creator_id": "writer-123",
  "status": "classified",
  "attribution": "likely_ai",
  "confidence": 0.82,
  "label": "Transparency label...",
  "signals": {
    "sentence_burstiness": {},
    "lexical_repetition": {}
  },
  "created_at": "2026-06-29T21:00:00+00:00"
}
```

### `POST /appeal`

Accepts:

```json
{
  "content_id": "uuid",
  "creator_id": "writer-123",
  "reasoning": "I drafted this myself and can provide notes."
}
```

Returns:

```json
{
  "event_type": "appeal",
  "content_id": "uuid",
  "creator_id": "writer-123",
  "status": "under review",
  "reasoning": "I drafted this myself and can provide notes.",
  "original_decision": {}
}
```

### `GET /log`

Returns the structured audit log as a JSON array.

## AI Tool Plan

### M3: Submission Endpoint + First Signal

Spec sections to provide to the AI tool:

- `Architecture`
- `Detection Signals`, especially `Signal 1: Sentence Burstiness`
- `API Surface`, especially `POST /submit`

Ask the AI tool to generate:

- A Flask app skeleton.
- A `POST /submit` endpoint that accepts `creator_id` and `text`.
- Input validation for minimum text length.
- A `sentence_burstiness_signal(text)` function that returns the specified signal object.
- A temporary response that includes the first signal output before final scoring is added.

Verification:

- Call `sentence_burstiness_signal` directly with a uniform paragraph and a rhythmically varied paragraph.
- Confirm the uniform paragraph gets a higher `ai_score`.
- Send a valid `POST /submit` request and confirm the response includes `content_id`, `creator_id`, and the first signal.
- Send text under 40 characters and confirm the endpoint returns `400`.

### M4: Second Signal + Confidence Scoring

Spec sections to provide to the AI tool:

- `Architecture`
- `Detection Signals`
- `Uncertainty Representation`
- `API Surface`

Ask the AI tool to generate:

- A `lexical_repetition_signal(text)` function with the specified output shape.
- A `classify_text(text)` function that runs both signals.
- Confidence scoring logic using the `0.75+`, `0.26-0.74`, and `0.00-0.25` ranges.
- A complete `POST /submit` response with attribution, confidence, label placeholder, and signals.

Verification:

- Test repeated, uniform text and confirm it trends toward `likely_ai`.
- Test varied, low-repetition prose and confirm it trends toward `likely_human` or `uncertain`.
- Test borderline creative writing and confirm it can produce `uncertain`.
- Confirm a `0.51` to `0.6` style score does not produce a high-confidence label.

### M5: Production Layer

Spec sections to provide to the AI tool:

- `Architecture`
- `Transparency Label Design`
- `Appeals Workflow`
- `API Surface`
- `Anticipated Edge Cases`

Ask the AI tool to generate:

- Label generation logic using the exact three label variants.
- Persistent JSON audit logging.
- A content status store.
- `POST /appeal`.
- `GET /log`.
- Rate limiting on `POST /submit`.

Verification:

- Confirm all three label variants are reachable with controlled input or direct classifier tests.
- Submit content, appeal it, and confirm the stored status changes to `under review`.
- Confirm `GET /log` shows classification and appeal events.
- Confirm each audit entry includes confidence, signals, label text, and timestamps.
- Confirm the rate limit is documented and enforced.

## Stretch Feature Rule

Before adding any stretch feature, update this file with the new component, data flow, API contract, and verification plan. Stretch work should not change the core labels, scoring thresholds, or appeal audit requirements without documenting the reason here first.
