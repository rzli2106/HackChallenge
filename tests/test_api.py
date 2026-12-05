"""Run from the repository root: python -m unittest discover -s tests -v."""

import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from flask import Flask


SRC = Path(__file__).resolve().parents[1] / "src"


class FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        # Friday in UTC, still Thursday (leap day) in New York.
        instant = datetime(2024, 3, 1, 2, 0, tzinfo=timezone.utc)
        return (
            instant.astimezone(tz) if tz else instant.astimezone().replace(tzinfo=None)
        )


class StudyBuddyAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        sys.path.insert(0, str(SRC))
        cls.addClassCleanup(sys.path.remove, str(SRC))

        # app.py creates its database during import. Redirect Flask's instance
        # directory first so even that initial create_all uses the test database.
        spec = importlib.util.spec_from_file_location("app", SRC / "app.py")
        cls.api = importlib.util.module_from_spec(spec)
        with patch.object(
            Flask, "auto_find_instance_path", return_value=temporary.name
        ):
            spec.loader.exec_module(cls.api)
        cls.api.app.config["TESTING"] = True
        with cls.api.app.app_context():
            engine = cls.api.db.engine
            cls.addClassCleanup(engine.dispose)
            engine.echo = False
            if (
                Path(engine.url.database).resolve().parent
                != Path(temporary.name).resolve()
            ):
                raise RuntimeError("Expected a temporary SQLite database")

    def setUp(self):
        self.client = self.api.app.test_client()
        clock = patch.object(self.api, "datetime", FixedClock)
        clock.start()
        self.addCleanup(clock.stop)
        self.profile = self.call("POST", "/api/users/", 201, {"name": "  Anthony  "})
        self.user = f"/api/users/{self.profile['id']}/"

    def call(self, method, path, status=200, body=None):
        response = self.client.open(path, method=method, json=body)
        self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        # The course response helpers return json.dumps(data).
        return json.loads(response.data)

    def session(self, ended_at, seconds=60):
        return self.call(
            "POST",
            self.user + "sessions/",
            201,
            {"ended_at": ended_at, "duration_seconds": seconds},
        )

    def test_profile_and_goal(self):
        self.assertEqual(self.profile["name"], "Anthony")
        self.assertEqual(self.profile["timezone"], "America/New_York")
        self.assertEqual(self.profile["daily_goal_minutes"], 120)
        self.call("POST", self.user + "goal/", 200, {"daily_goal_minutes": 180})
        for value in [0, True, "60"]:
            with self.subTest(value=value):
                self.call(
                    "POST", self.user + "goal/", 400, {"daily_goal_minutes": value}
                )
        self.assertEqual(self.call("GET", self.user)["daily_goal_minutes"], 180)
        self.call("POST", "/api/users/", 400, {"name": " "})
        self.call("GET", "/api/users/999999/goal/", 405)
        self.call("POST", "/api/users/999999/goal/", 404, {"daily_goal_minutes": 1})

    def test_session_retry_and_conflict(self):
        path = self.user + "sessions/"
        data = {
            "ended_at": "2024-03-01T01:00:00Z",
            "duration_seconds": 1500,
            "mode": "stopwatch",
            "client_id": str(uuid4()),
        }
        saved = self.call("POST", path, 201, data)
        self.assertEqual(saved["mode"], "stopwatch")
        retry = dict(data, ended_at="2024-02-29T20:00:00-05:00")
        self.assertEqual(self.call("POST", path, 200, retry), saved)
        self.call("POST", path, 409, dict(data, duration_seconds=3000))
        self.assertEqual(self.call("GET", self.user)["sessions"], [saved])
        self.call("POST", path, 400, dict(data, client_id="invalid"))
        self.call("POST", path, 400, dict(data, mode="other"))

    def test_local_calendar_and_deleted_session(self):
        self.call("POST", self.user + "goal/", 200, {"daily_goal_minutes": 2})
        first = self.session("2024-02-29T23:30:00Z")
        second = self.session("2024-03-01T01:00:00Z")
        self.assertEqual(first["mode"], "timer")
        self.assertEqual(second["study_date"], "2024-02-29")
        month = self.call("GET", self.user + "calendar/")
        self.assertEqual(month["month"], "2024-02")
        self.assertEqual(len(month["days"]), 29)
        self.assertFalse(month["days"][0]["studied"])
        self.assertEqual(
            month["days"][-1],
            {
                "date": "2024-02-29",
                "studied_seconds": 120,
                "studied": True,
                "goal_met": True,
            },
        )
        self.call("DELETE", f"/api/sessions/{second['id']}/")
        day = self.call("GET", self.user + "calendar/?month=2024-02")["days"][-1]
        self.assertEqual(day["studied_seconds"], 60)
        self.assertFalse(day["goal_met"])
        self.call("GET", self.user + "calendar/?month=2024-13", 400)

    def test_streak_and_bear_levels(self):
        def dashboard():
            return self.call("GET", self.user + "dashboard/")

        self.assertEqual(dashboard()["bear"]["state"], "sleeping")
        for day in range(23, 28):
            self.session(f"2024-02-{day}T17:00:00Z")
        self.assertEqual(dashboard()["streak_days"], 0)  # Yesterday is missing.
        yesterday = self.session("2024-02-28T17:00:00Z")
        before = dashboard()
        self.assertEqual(
            (before["streak_days"], before["bear"]["state"]), (6, "coffee")
        )
        self.assertEqual(before["studied_seconds"], 0)
        self.assertEqual(before["bear"]["next_level_days"], 7)
        self.session("2024-02-29T17:00:00Z")
        today = dashboard()
        self.assertEqual(
            (today["streak_days"], today["bear"]["state"]), (7, "study_mode")
        )
        self.assertIsNone(today["bear"]["next_state"])
        self.assertEqual(today["studied_seconds"], 60)
        self.assertEqual(len(today["week"]), 7)
        self.assertEqual(today["week"][0]["date"], "2024-02-26")
        self.assertEqual(today["week"][-1]["date"], "2024-03-03")
        self.call("DELETE", f"/api/sessions/{yesterday['id']}/")
        after = dashboard()
        self.assertEqual((after["streak_days"], after["bear"]["state"]), (1, "awake"))

    def test_task_lifecycle_and_upcoming_task(self):
        path = self.user + "tasks/"
        self.call("POST", path, 201, {"title": "Undated"})
        overdue = self.call(
            "POST", path, 201, {"title": "Overdue", "due_at": "2024-02-28T10:00:00Z"}
        )
        task = self.call(
            "POST",
            path,
            201,
            {"title": " Quiz ", "due_at": "2024-03-02T10:00:00-05:00"},
        )
        detail = path + str(task["id"]) + "/"
        self.assertEqual(task["due_at"], "2024-03-02T15:00:00Z")
        self.assertEqual(
            self.call("GET", self.user + "dashboard/")["upcoming_task"], task
        )
        tasks = self.call("GET", path)["tasks"]
        self.assertEqual([t["title"] for t in tasks], ["Overdue", "Quiz", "Undated"])
        self.call("POST", detail, 400, {"title": "Changed", "completed": "yes"})
        done = self.call("POST", detail, 200, {"completed": True, "due_at": None})
        self.assertEqual(done["title"], "Quiz")
        self.assertIsNone(done["due_at"])
        self.assertEqual(self.call("GET", path)["tasks"][-1], done)
        self.assertIsNone(self.call("GET", self.user + "dashboard/")["upcoming_task"])
        self.assertEqual(self.call("DELETE", detail), done)
        self.call("DELETE", detail, 404)
        self.assertEqual(self.call("GET", path)["tasks"][0], overdue)

    def test_user_scoping(self):
        self.session("2024-03-01T01:00:00Z")
        task = self.call("POST", self.user + "tasks/", 201, {"title": "Quiz"})
        other = self.call("POST", "/api/users/", 201, {"name": "B"})
        base = f"/api/users/{other['id']}/"
        self.assertEqual(self.call("GET", base + "tasks/")["tasks"], [])
        self.assertEqual(self.call("GET", base + "dashboard/")["streak_days"], 0)
        self.assertFalse(self.call("GET", base + "calendar/")["days"][-1]["studied"])
        detail = base + f"tasks/{task['id']}/"
        self.call("POST", detail, 404, {"completed": True})
        self.call("DELETE", detail, 404)
        self.assertEqual(self.call("GET", self.user + "tasks/")["tasks"], [task])
