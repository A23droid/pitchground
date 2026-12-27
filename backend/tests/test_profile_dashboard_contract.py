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
from app.db import Base
from app.models import Attempt, AttemptMetrics, Learner, Session as Practice
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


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
