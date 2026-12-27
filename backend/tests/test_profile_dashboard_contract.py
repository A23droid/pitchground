"""Regression coverage for the profile collections consumed by Vercel."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.api.rest.learners import profile
from app.api.rest.attempts import get_attempt
from app.api.rest.sessions import practice_report
from app.ml.types import SignalBundle
from app.services.answer_review import DIMENSIONS
from app.services.performance import overall
from app.services.practice_report import REPORT_VERSION
from app.db import Base
from app.models import Attempt, AttemptMetrics, Learner, Session as Practice
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


def recorded(fluency=.8, structure=.8, content=.8, language="en"):
    text = "A primary key uniquely identifies each record in a table."
    criteria = {key: content for key in DIMENSIONS}
    criteria.update(clarity=.8, structure=structure)
    review = {key: dict(score=score, proof=text, reason="Direct answer", fix="Give an example")
              for key, score in criteria.items()}
    return SignalBundle.model_validate({
        "attempt_id": "fixture", "transcript": {"text": text},
        "quality": {"audio_ok": True, "video_ok": False},
        "provenance": {"source": "recorded_media", "interview_version": "interview-evidence-v1",
                       "speech_timing": {"status": "complete", "source": "word_timestamps"}},
        "language": {"primary": language, "primary_ratio": 1},
        "acoustic": {"duration_sec": 6, "speech_duration_sec": 5, "wpm": 110,
                     "filler_detection": {"status": "complete"}, "filler_rate": 0, "filler_count": 0},
        "content": {**criteria, "validation_status": "llm_reviewed", "review": review},
        "fused": {"fluency": fluency, "structure": structure, "content": content,
                  "language_stability": 1, "composure": .906},
    })


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.db = Session(engine)
        self.addCleanup(self.db.close)
        self.learner = Learner(email="performance@example.invalid", display_name="Test learner")
        self.db.add(self.learner)
        self.db.commit()

    def practice(self, phase="completed", mode="interview", **rounds):
        session = Practice(learner=self.learner, topic="Keys", mode=mode, phase=phase, language="Hindi")
        self.db.add(session)
        for role, bundle in rounds.items():
            attempt = Attempt(session=session, role=role, analysis_status="complete")
            self.db.add(attempt)
            self.db.flush()
            bundle.attempt_id = attempt.id
            attempt.metrics = AttemptMetrics(signal_bundle_json=bundle.model_dump_json())
        self.db.commit()
        return session

    def result(self):
        return profile(self.learner.id, db=self.db, current=self.learner)

    def test_failed_review_cannot_turn_fluency_and_language_share_into_96(self):
        partial = recorded(fluency=.985)
        partial.fused.structure = partial.fused.content = None
        partial.content.validation_status = "unavailable"
        partial.provenance["review_error"] = "invalid_response"
        practice = self.practice(baseline=partial)
        data = get_attempt(practice.id, partial.attempt_id, db=self.db, learner=self.learner)
        self.assertIsNone(data["metrics"]["overall_score"])
        self.assertEqual(data["metrics"]["fused"]["fluency"], .985)
        result = self.result()
        self.assertEqual(result["sessions_completed"], 1)
        self.assertEqual(result["scored_sessions"], 0)
        self.assertIsNone(result["recent_sessions"][0]["overall_score"])
        self.assertIsNone(result["mode_usage"]["interview"]["average_score"])
        self.assertEqual(result["language_scores"], [])
        self.assertIsNone(result["recommendation"])

    def test_fixed_denominator_keeps_real_zero_and_ignores_optional_camera(self):
        bundle = recorded(fluency=.9, structure=.6, content=.3)
        self.assertEqual(overall(bundle), 60)
        bundle.fused.presence = 1
        bundle.fused.language_stability = 0
        self.assertEqual(overall(bundle), 60)
        self.assertEqual(overall(recorded(0, 0, 0)), 0)
        bundle.content.review["clarity"]["proof"] = "Never spoken"
        self.assertIsNone(overall(bundle))
        bundle = recorded()
        bundle.provenance["speech_timing"]["status"] = "partial"
        self.assertIsNone(overall(bundle))
        bundle = recorded()
        bundle.acoustic.filler_detection["status"] = "unavailable"
        self.assertIsNone(overall(bundle))

    def test_unfinished_interview_only_appears_in_recent_activity(self):
        session = self.practice(phase="pressure_analyzed", baseline=recorded(), pressure=recorded(.3))
        result = self.result()
        self.assertEqual(result["recent_sessions"][0]["id"], session.id)
        self.assertTrue(result["recent_sessions"][0]["metrics_verified"])
        self.assertIsNone(result["recent_sessions"][0]["overall_score"])
        for key in ("progress", "dimensions", "pressure_drops", "language_scores"):
            self.assertEqual(result[key], [], key)
        for key in ("sessions_completed", "streak_days", "scored_sessions"):
            self.assertEqual(result[key], 0, key)
        self.assertEqual(result["mode_usage"], {})
        self.assertIsNone(result["latest_snapshot"])
        self.assertIsNone(result["recommendation"])
        session.phase = "completed"
        self.db.commit()
        result = self.result()
        self.assertEqual(result["sessions_completed"], 1)
        self.assertEqual(result["mode_usage"]["interview"]["sessions"], 1)
        self.assertEqual(len(result["progress"]), 1)
        self.assertEqual(result["pressure_drops"], [50])

    def test_missing_final_take_does_not_reuse_baseline(self):
        session = self.practice(baseline=recorded())
        self.db.add(Attempt(session=session, role="pressure", analysis_status="failed"))
        self.db.commit()
        result = self.result()
        self.assertIsNone(result["recent_sessions"][0]["overall_score"])
        self.assertIsNone(result["latest_snapshot"])
        self.assertEqual(result["progress"], [])
        self.assertEqual(result["scored_sessions"], 0)

    def test_cached_coaching_cannot_reuse_a_score_after_a_failed_round(self):
        opening = recorded()
        session = self.practice(mode="debate", opening=opening)
        self.db.add(Attempt(session=session, role="closing", analysis_status="failed"))
        session.current_action_json = json.dumps({"practice_report": {
            "report_version": REPORT_VERSION, "attempt_ids": [opening.attempt_id],
            "analysis": {"overallScore": 96, "rebuttalScore": 96},
        }})
        self.db.commit()
        report = practice_report(session.id, db=self.db, learner=self.learner)
        self.assertEqual(report["analysis"]["openingScore"], 80)
        self.assertIsNone(report["analysis"]["rebuttalScore"])
        self.assertIsNone(report["analysis"]["overallScore"])

    def test_failed_earlier_round_does_not_disappear_from_session_score(self):
        session = self.practice(baseline=recorded(), pressure=recorded())
        baseline = next(a for a in session.attempts if a.role == "baseline")
        baseline.analysis_status = "failed"
        self.db.commit()
        result = self.result()
        self.assertIsNone(result["recent_sessions"][0]["overall_score"])
        self.assertIsNone(result["mode_usage"]["interview"]["average_score"])
        self.assertEqual(result["scored_sessions"], 0)

    def test_partial_round_suppresses_delta_and_is_excluded_from_mode_average(self):
        partial = recorded()
        partial.content = None
        self.practice(baseline=partial, pressure=recorded(.7))
        self.practice(baseline=recorded(.9, .6, .3))
        self.practice(phase="baseline_analyzed", baseline=recorded(.1))
        result = self.result()
        self.assertEqual(result["sessions_completed"], 2)
        self.assertEqual(result["mode_usage"]["interview"], {"sessions": 2, "average_score": 60})
        current, complete, incomplete = result["recent_sessions"]
        self.assertIsNone(current["overall_score"])
        self.assertEqual(complete["overall_score"], 60)
        self.assertIsNone(incomplete["overall_score"])
        self.assertIsNone(incomplete["score_delta"])

    def test_delivery_uses_detected_language_and_weights_sessions_equally(self):
        self.practice(baseline=recorded(.2, .4), pressure=recorded(.2, .4))
        self.practice(baseline=recorded(.8, 1))
        self.practice(baseline=recorded(language="unknown"))
        result = self.result()
        self.assertEqual(len(result["language_scores"]), 1)
        entry = result["language_scores"][0]
        self.assertEqual(entry["language"], "en")
        self.assertEqual(entry["sessions"], 2)
        self.assertAlmostEqual(entry["score"], 60)

    def test_paired_diagnostic_uses_same_delivery_measure_as_language_badges(self):
        self.practice(mode="language-diagnostic", comfortable=recorded(.6, .8, language="hi"),
                      english=recorded(.2, .6))
        result = self.result()
        self.assertEqual(result["language_comparison"]["comfortable_score"], 70)
        self.assertEqual(result["language_comparison"]["english_score"], 40)
        self.assertEqual({s["language"]: round(s["score"]) for s in result["language_scores"]},
                         {"hi": 70, "en": 40})

    def test_recommendation_prioritizes_repeated_pressure_loss_and_stops_after_recovery(self):
        self.assertIsNone(self.result()["recommendation"])
        self.practice(baseline=recorded(.9, .2), pressure=recorded(.6, .2), retry=recorded(.8, .2))
        self.assertIsNone(self.result()["recommendation"])
        self.practice(baseline=recorded(.9, .2), pressure=recorded(.6, .2), retry=recorded(.8, .2))
        suggestion = self.result()["recommendation"]
        self.assertEqual(suggestion["weakness"], "fluency")
        self.assertEqual(suggestion["mode"], "interview")
        self.assertIn("30 points", suggestion["reason"])
        self.practice(baseline=recorded(), pressure=recorded())
        self.assertIsNone(self.result()["recommendation"])

    def test_repeated_difficulty_beats_a_single_low_outlier(self):
        self.practice(baseline=recorded(.65, .9))
        self.practice(baseline=recorded(.65, .1))
        suggestion = self.result()["recommendation"]
        self.assertEqual(suggestion["weakness"], "fluency")
        self.assertEqual(suggestion["mode"], "impromptu")


class DashboardProfileContractTests(unittest.TestCase):
    def make_profile(self, structures=()):
        # The profile now reads verified attempt bundles, not legacy summary rows.
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            learner = Learner(email="profile@example.invalid", display_name="Test learner")
            db.add(learner)
            for index, structure in enumerate(structures):
                session = Practice(learner=learner, topic="Gardening", mode="impromptu", phase="completed")
                attempt = Attempt(id=str(index), session=session, role="baseline", analysis_status="complete")
                attempt.metrics = AttemptMetrics(signal_bundle_json=json.dumps({
                    "attempt_id": attempt.id, "quality": {"audio_ok": True},
                    "provenance": {"source": "recorded_media"}, "language": {},
                    "transcript": {"text": "Plants use their roots to take up water from the soil."},
                    "acoustic": {"duration_sec": 6, "speech_duration_sec": 5, "wpm": 110},
                    "fused": {"structure": structure, "fluency": .8},
                }))
                db.add(attempt)
            db.commit()
            return profile(learner.id, db=db, current=learner)

    def test_new_learner_has_all_collections_used_by_deployed_frontend(self):
        result = self.make_profile()
        for key in ("dimensions", "pressure_drops", "language_scores", "progress", "recent_sessions"):
            self.assertEqual(result[key], [], key)
        self.assertIsNone(result["language_comparison"])
        self.assertIsNone(result["latest_snapshot"])

    def test_recorded_dimensions_survive_without_fabricated_history(self):
        result = self.make_profile([.64, .80])
        structure = next(d for d in result["dimensions"] if d["id"] == "structure")
        self.assertEqual(structure["score"], 72.0)
        self.assertEqual(structure["n"], 2)
        self.assertEqual([p["structure"] for p in result["progress"]], [64, 80])
        for key in ("pressure_drops", "language_scores"):
            self.assertEqual(result[key], [])

    def test_another_learners_profile_remains_forbidden(self):
        db = MagicMock()
        db.get.return_value = SimpleNamespace(id="other-learner")
        with self.assertRaises(HTTPException) as error:
            profile("other-learner", db=db, current=SimpleNamespace(id="learner-1"))
        self.assertEqual(error.exception.status_code, 403)
        db.query.assert_not_called()


if __name__ == "__main__":
    unittest.main()
