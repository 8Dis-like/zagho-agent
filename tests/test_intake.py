from datetime import datetime
from unittest import TestCase
from zoneinfo import ZoneInfo

from habit_agent.config import CategoryDefinition
from habit_agent.intake import IntakeError, parse_quick_log


class QuickLogTests(TestCase):
    def setUp(self):
        self.categories = {
            "reading": CategoryDefinition("reading", "Reading", "#4F8EF7", ("article", "paper")),
            "watching": CategoryDefinition("watching", "Watching", "#A855F7", ("youtube", "video")),
        }
        self.now = datetime(2026, 11, 28, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    def test_parses_duration_link_category_and_device(self):
        activity = parse_quick_log(
            "log 1h 15m A video essay https://youtube.com/watch?v=1 #reading on iPad",
            occurred_at=self.now,
            categories=self.categories,
            default_category="reading",
            default_device="MacBook",
        )
        self.assertEqual(activity.duration_minutes, 75)
        self.assertEqual(activity.title, "A video essay")
        self.assertEqual(activity.url, "https://youtube.com/watch?v=1")
        self.assertEqual(activity.category, "reading")
        self.assertEqual(activity.device, "iPad")

    def test_requires_duration(self):
        with self.assertRaises(IntakeError):
            parse_quick_log(
                "An article without duration",
                occurred_at=self.now,
                categories=self.categories,
                default_category="reading",
                default_device="MacBook",
            )
