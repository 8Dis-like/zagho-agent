import os
import tempfile
from pathlib import Path
from unittest import TestCase

from habit_agent.maintenance import clear_monitor_output_log


class MonitorOutputMaintenanceTests(TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tempdir.name) / ".data"
        self.data_dir.mkdir()

    def tearDown(self):
        self.tempdir.cleanup()

    def test_clears_in_place_while_an_append_writer_stays_open(self):
        log_path = self.data_dir / "monitor.out.log"
        error_path = self.data_dir / "monitor.err.log"
        log_path.write_text("completed monitoring window\n", encoding="utf-8")
        error_path.write_text("keep this separate\n", encoding="utf-8")
        before = log_path.stat()
        writer = os.open(log_path, os.O_WRONLY | os.O_APPEND)
        try:
            result = clear_monitor_output_log(self.data_dir)
            after = log_path.stat()
            self.assertTrue(result.existed)
            self.assertEqual(result.previous_bytes, len("completed monitoring window\n"))
            self.assertEqual((after.st_dev, after.st_ino), (before.st_dev, before.st_ino))
            self.assertEqual(log_path.read_bytes(), b"")

            os.write(writer, b"fresh monitoring window\n")
        finally:
            os.close(writer)

        self.assertEqual(log_path.read_text(encoding="utf-8"), "fresh monitoring window\n")
        self.assertEqual(error_path.read_text(encoding="utf-8"), "keep this separate\n")

    def test_absent_log_is_a_safe_no_op(self):
        result = clear_monitor_output_log(self.data_dir)

        self.assertFalse(result.existed)
        self.assertEqual(result.previous_bytes, 0)

    def test_refuses_a_non_regular_target(self):
        log_path = self.data_dir / "monitor.out.log"
        log_path.mkdir()

        with self.assertRaisesRegex(ValueError, "non-regular"):
            clear_monitor_output_log(self.data_dir)

    def test_refuses_a_symlink(self):
        target = self.data_dir / "outside.log"
        target.write_text("must not be touched\n", encoding="utf-8")
        (self.data_dir / "monitor.out.log").symlink_to(target)

        with self.assertRaisesRegex(ValueError, "non-regular"):
            clear_monitor_output_log(self.data_dir)
        self.assertEqual(target.read_text(encoding="utf-8"), "must not be touched\n")
