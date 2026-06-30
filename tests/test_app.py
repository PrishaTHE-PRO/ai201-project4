import tempfile
import unittest
from pathlib import Path

import app as app_module


class ProvenanceGuardTest(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        app_module.DATA_DIR = Path(self.tempdir.name)
        app_module.AUDIT_LOG_PATH = app_module.DATA_DIR / "audit_log.jsonl"
        app_module.DECISIONS_PATH = app_module.DATA_DIR / "decisions.json"
        self.app = app_module.create_app()
        self.client = self.app.test_client()

    def tearDown(self):
        self.tempdir.cleanup()

    def test_submit_returns_structured_classification(self):
        response = self.client.post(
            "/submit",
            json={
                "creator_id": "writer-1",
                "text": (
                    "The room was quiet. I waited by the window, counting buses and "
                    "watching rain gather on the sill. Then the phone rang, and the "
                    "whole afternoon changed shape."
                ),
            },
        )

        self.assertEqual(response.status_code, 201)
        data = response.get_json()
        self.assertIn(data["attribution"], {"likely_ai", "likely_human", "uncertain"})
        self.assertIn("confidence", data)
        self.assertIn("ai_probability", data)
        self.assertIn("label", data)
        self.assertIn("sentence_burstiness", data["signals"])
        self.assertIn("lexical_repetition", data["signals"])
        self.assertIn("metrics", data["signals"]["lexical_repetition"])

    def test_submit_writes_structured_audit_log(self):
        response = self.client.post(
            "/submit",
            json={
                "creator_id": "test-user-1",
                "text": (
                    "The sun dipped below the horizon, painting the sky in hues of "
                    "amber and rose. I sat on the porch, coffee in hand, watching "
                    "the neighborhood slowly go quiet."
                ),
            },
        )
        self.assertEqual(response.status_code, 201)
        content_id = response.get_json()["content_id"]

        log_response = self.client.get("/log")
        events = log_response.get_json()["entries"]
        self.assertEqual(log_response.status_code, 200)
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["event_type"], "classification")
        self.assertEqual(event["content_id"], content_id)
        self.assertEqual(event["creator_id"], "test-user-1")
        self.assertEqual(event["status"], "classified")
        self.assertFalse(event["appeal_filed"])
        self.assertIn("attribution", event)
        self.assertIn("sentence_burstiness_score", event)
        self.assertIn("lexical_repetition_score", event)
        self.assertIn("ai_probability", event)

    def test_four_calibration_inputs_span_expected_ranges(self):
        clearly_ai = (
            "Artificial intelligence represents a transformative paradigm shift in modern society. "
            "It is important to note that while the benefits of AI are numerous, it is equally "
            "essential to consider the ethical implications. Furthermore, stakeholders across "
            "various sectors must collaborate to ensure responsible deployment."
        )
        clearly_human = (
            "ok so i finally tried that new ramen place downtown and honestly? underwhelming. "
            "the broth was fine but they put WAY too much sodium in it and i was thirsty for "
            "like three hours after. my friend got the spicy version and said it was better. "
            "probably won't go back unless someone drags me there"
        )
        formal_human = (
            "The relationship between monetary policy and asset price inflation has been "
            "extensively studied in the literature. Central banks face a fundamental tension "
            "between their mandate for price stability and the unintended consequences of "
            "prolonged low interest rates on equity and real estate valuations."
        )
        edited_ai = (
            "I've been thinking a lot about remote work lately. There are genuine tradeoffs - "
            "flexibility and no commute on one side, isolation and blurred work-life boundaries "
            "on the other. Studies show productivity varies widely by individual and role type."
        )

        ai_result = app_module.classify_text(clearly_ai)
        human_result = app_module.classify_text(clearly_human)
        formal_result = app_module.classify_text(formal_human)
        edited_result = app_module.classify_text(edited_ai)

        self.assertEqual(ai_result["attribution"], "likely_ai")
        self.assertEqual(human_result["attribution"], "likely_human")
        self.assertEqual(formal_result["attribution"], "uncertain")
        self.assertEqual(edited_result["attribution"], "uncertain")
        self.assertGreater(ai_result["ai_probability"], human_result["ai_probability"])

    def test_label_function_returns_all_three_exact_variants(self):
        self.assertEqual(app_module.label_for_score(0.9), ("likely_ai", 0.9, app_module.AI_LABEL))
        self.assertEqual(app_module.label_for_score(0.1), ("likely_human", 0.9, app_module.HUMAN_LABEL))
        self.assertEqual(app_module.label_for_score(0.6), ("uncertain", 0.6, app_module.UNCERTAIN_LABEL))

    def test_submit_reaches_all_three_label_variants(self):
        cases = [
            (
                "likely_ai",
                app_module.AI_LABEL,
                "Artificial intelligence represents a transformative paradigm shift in modern society. "
                "It is important to note that while the benefits of AI are numerous, it is equally "
                "essential to consider the ethical implications. Furthermore, stakeholders across "
                "various sectors must collaborate to ensure responsible deployment.",
            ),
            (
                "likely_human",
                app_module.HUMAN_LABEL,
                "ok so i finally tried that new ramen place downtown and honestly? underwhelming. "
                "the broth was fine but they put WAY too much sodium in it and i was thirsty for "
                "like three hours after. my friend got the spicy version and said it was better. "
                "probably won't go back unless someone drags me there",
            ),
            (
                "uncertain",
                app_module.UNCERTAIN_LABEL,
                "I've been thinking a lot about remote work lately. There are genuine tradeoffs - "
                "flexibility and no commute on one side, isolation and blurred work-life boundaries "
                "on the other. Studies show productivity varies widely by individual and role type.",
            ),
        ]

        for expected_attribution, expected_label, text in cases:
            response = self.client.post(
                "/submit",
                json={"creator_id": "label-test", "text": text},
            )
            self.assertEqual(response.status_code, 201)
            data = response.get_json()
            self.assertEqual(data["attribution"], expected_attribution)
            self.assertEqual(data["label"], expected_label)

    def test_appeal_updates_status_and_logs_original_decision(self):
        submit_response = self.client.post(
            "/submit",
            json={
                "creator_id": "writer-appeal",
                "text": (
                    "The relationship between monetary policy and asset price inflation has been "
                    "extensively studied in the literature. Central banks face a fundamental tension "
                    "between their mandate for price stability and the unintended consequences of "
                    "prolonged low interest rates on equity and real estate valuations."
                ),
            },
        )
        content_id = submit_response.get_json()["content_id"]

        appeal_response = self.client.post(
            "/appeal",
            json={
                "content_id": content_id,
                "creator_reasoning": (
                    "I wrote this myself from personal experience, and my writing style may appear formal."
                ),
            },
        )

        self.assertEqual(appeal_response.status_code, 201)
        appeal = appeal_response.get_json()
        self.assertEqual(appeal["status"], "under_review")
        self.assertTrue(appeal["appeal_filed"])
        self.assertIn("appeal_reasoning", appeal)
        self.assertIn("original_decision", appeal)

        events = self.client.get("/log").get_json()["entries"]
        self.assertEqual(events[-1]["event_type"], "appeal")
        self.assertEqual(events[-1]["content_id"], content_id)
        self.assertEqual(events[-1]["status"], "under_review")
        self.assertIn("appeal_reasoning", events[-1])

    def test_submit_rate_limit_triggers_after_ten_requests(self):
        text = "This is a test submission for rate limit testing purposes only. It is long enough."
        statuses = [
            self.client.post(
                "/submit",
                json={"creator_id": "ratelimit-test", "text": text},
            ).status_code
            for _ in range(12)
        ]

        self.assertEqual(statuses[:10], [201] * 10)
        self.assertEqual(statuses[10:], [429, 429])


if __name__ == "__main__":
    unittest.main()
