"""Cover the timezone and private-state rules of the macOS publisher."""

from datetime import datetime, timezone
import importlib.util
import stat
from pathlib import Path
import tempfile
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "memory_publisher", ROOT / "deploy/macos/memory-publisher.py"
)
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)


class MacMemoryPublisherTests(TestCase):
    def test_current_slot_is_always_a_shanghai_six_hour_boundary(self):
        instant = datetime(2026, 12, 13, 4, 17, tzinfo=timezone.utc)
        slot = publisher.current_slot(instant)
        self.assertEqual(slot.isoformat(), "2026-12-13T12:00:00+08:00")

    def test_slot_state_is_owner_only_and_round_trips(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            slot = datetime(2026, 12, 13, 18, tzinfo=publisher.SHANGHAI)
            publisher.write_last_slot(state, slot)
            self.assertEqual(publisher.read_last_slot(state), slot)
            self.assertEqual(stat.S_IMODE((state / publisher.SLOT_STATE).stat().st_mode), 0o600)
