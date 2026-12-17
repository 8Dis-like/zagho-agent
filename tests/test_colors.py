import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from habit_agent.cli import main
from habit_agent.colors import ColorGuide, suggest
from habit_agent.config import AgentSettings, example_configuration
from habit_agent.memory import render_monthly_evidence
from habit_agent.service import HabitAgent


class ColorGuideTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / "test.json"
        self.config.write_text(json.dumps(example_configuration()))
        self.agent = HabitAgent(AgentSettings.load(self.config))
        self.addCleanup(self.agent.store.close)
        self.guide = ColorGuide(self.agent)

    def test_confirming_and_correcting_persist_without_training_on_queries(self):
        def command(*args):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["--config", str(self.config), "colors", *args]), 0)
            return json.loads(output.getvalue())

        self.assertEqual(command("suggest", "New item")["status"], "unknown")
        command("learn", "New item", "#12abef")
        self.assertEqual(command("suggest", "NEW  item")["color"], "#12ABEF")
        command("learn", "New item", "#AABBCC")
        self.assertEqual(command("status")["confirmed"], 1)
        self.assertEqual(command("suggest", "new item")["color"], "#AABBCC")
        command("forget", "new item")
        self.assertEqual(command("status")["confirmed"], 0)

    def test_topic_hints_disambiguate_same_title_and_transfer_to_new_titles(self):
        self.guide.learn("Field notes", "wetlands", "#00AA00")
        self.guide.learn("Field notes", "geology", "#A00000")
        self.assertEqual(self.guide.suggest("Field notes")["status"], "ambiguous")
        self.assertEqual(self.guide.suggest("Field notes", "wetlands")["status"], "confirmed")
        self.assertEqual(self.guide.suggest("New field observations", "geology")["color"], "#A00000")
        self.assertEqual(self.guide.suggest("Orbital dynamics")["status"], "unknown")

    def test_chinese_and_series_matches_and_conflicting_shades(self):
        rows = [("潮汐能发电", "", "#285030", False), ("潮汐能设备", "", "#285030", False)]
        self.assertEqual(suggest(rows, "潮汐能技术")["status"], "suggested")
        rows = [("MoonQuestS1E1", "", "#404040", False),
                ("MoonQuestS2E1", "", "#CCCCCC", False)]
        result = suggest(rows, "MoonQuestS2E2")
        self.assertIsNone(result["color"])
        self.assertEqual(result["status"], "ambiguous")
        self.assertIn("lightness", result["reason"])
        self.assertEqual(len(result["choices"]), 2)
        self.assertEqual(suggest([rows[0]] * 6, "MoonQuestS2E2")["status"], "tentative")

    def test_same_title_snapshot_and_explicit_choice_take_priority(self):
        month = "2025-02"
        rows = [("2025-02-01", "C1", "Ridge walk", "#BBDDEE"),
                ("2025-02-02", "D2", "Ridge geology", "#443311")]
        with patch("habit_agent.colors.read_month", return_value=rows):
            for _ in range(2):
                self.assertEqual(self.guide.import_month(month, object())["imported"], 2)
        self.guide.learn("Ridge walk", "", "#123456")
        changed = [("2025-02-01", "C1", "Ridge walk", "#FFFF22")]
        with patch("habit_agent.colors.read_month", return_value=changed):
            self.assertEqual(self.guide.import_month(month, object())["imported"], 1)
        self.assertEqual(self.guide.suggest("Ridge walk")["color"], "#123456")
        self.guide.forget("Ridge walk")
        self.assertEqual(self.guide.suggest("Ridge walk")["color"], "#FFFF22")
        with patch("habit_agent.colors.read_month", return_value=[]), self.assertRaises(ValueError):
            self.guide.import_month(month, object())
        self.assertEqual(self.guide.status()["imported"], 1)
        self.assertEqual(self.guide.suggest("geology")["status"], "unknown")

    def test_private_color_data_never_enters_aggregate_memory_or_activity_log(self):
        self.guide.learn("PrivateTitle", "PrivateContext", "#1B2C3D")
        self.agent.store.replace_color_month("2025-01", [("2025-01-01", "C1", "Hidden", "#88CC22")])
        evidence, activities, cells = render_monthly_evidence(
            self.agent.store, month="2025-01", timezone=self.agent.timezone,
            timezone_name=self.agent.settings.timezone,
        )
        self.assertEqual((activities, cells), (0, 0))
        for value in ("PrivateTitle", "PrivateContext", "#1B2C3D", "Hidden", "#88CC22"):
            self.assertNotIn(value, evidence)

    def test_invalid_choices_and_duplicate_coordinates_do_not_mutate_history(self):
        for title, color in [(" ", "#004422"), ("Valid", "red"), ("Valid", "#00000000")]:
            with self.assertRaises(ValueError):
                self.guide.learn(title, "", color)
        row = ("2025-02-01", "C1", "Forest", "#CCDDDD")
        with self.assertRaises(ValueError):
            self.agent.store.replace_color_month("2025-02", [row, row])
        self.assertEqual(self.guide.status()["palette"], [])
