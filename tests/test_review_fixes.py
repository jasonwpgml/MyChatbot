import io
import logging
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from dotenv import load_dotenv as real_load_dotenv

import database as db
import page_1
import page_4
from tests import test_pages
from tests.test_pages import StopPage


class ChatReviewTests(unittest.TestCase):
    setUp = test_pages.ChatTests.setUp

    def delete_room_during_request(self, outcome):
        def respond(**kwargs):
            # Another browser session deletes the room while the API call is pending.
            db.delete_chat_room(self.st.session_state.current_room_id)
            if isinstance(outcome, Exception):
                raise outcome
            return MagicMock(output_text=outcome)

        self.create.side_effect = respond
        with self.assertRaises(StopPage):
            page_1.main()
        return [call.args[0] for call in self.st.error.call_args_list]

    def test_room_deleted_while_waiting_for_reply_is_reported(self):
        errors = self.delete_room_during_request("reply")
        self.assertEqual(len(errors), 1)
        self.assertIn("삭제", errors[0])
        self.st.markdown.assert_any_call("reply")

    def test_room_deleted_while_request_fails_keeps_api_error_visible(self):
        errors = self.delete_room_during_request(RuntimeError("offline"))
        self.assertEqual(len(errors), 2)
        self.assertIn("offline", errors[0])
        self.assertIn("삭제", errors[1])

    def click(self, clear=False, delete=False):
        # Button order on the page: create room, clear conversation, delete room.
        self.st.button.side_effect = [False, clear, delete]
        self.st.chat_input.return_value = None
        try:
            page_1.main()
        except StopPage:
            return True
        return False

    def test_clear_after_room_deleted_elsewhere_keeps_fallback_room(self):
        rid = db.create_chat_room(page_1.DEFAULT_ROOM_NAME)
        db.add_message(rid, "user", "keep")
        # setUp leaves the session pointing at room 999, which no longer exists.
        self.assertFalse(self.click(clear=True))
        self.assertEqual([m["content"] for m in db.get_messages(rid)], ["keep"])
        self.st.warning.assert_called_once()

    def test_delete_after_room_deleted_elsewhere_keeps_fallback_room(self):
        other = db.create_chat_room("first room")
        db.add_message(other, "user", "keep")
        db.create_chat_room(page_1.DEFAULT_ROOM_NAME)
        self.assertFalse(self.click(delete=True))
        self.assertEqual([m["content"] for m in db.get_messages(other)], ["keep"])
        self.assertEqual(len(db.get_chat_rooms()), 2)
        self.st.warning.assert_called_once()

    def test_clear_and_delete_still_apply_to_a_valid_selection(self):
        default = db.create_chat_room(page_1.DEFAULT_ROOM_NAME)
        rid = db.create_chat_room("room")
        for room in (default, rid):
            db.add_message(room, "user", "question")
        self.st.session_state.current_room_id = rid
        self.assertTrue(self.click(clear=True))
        self.assertEqual(db.get_messages(rid), [])
        self.assertEqual(len(db.get_messages(default)), 1)
        self.assertTrue(self.click(delete=True))
        self.assertEqual([room["id"] for room in db.get_chat_rooms()], [default])
        self.assertEqual(len(db.get_messages(default)), 1)
        self.st.warning.assert_not_called()

    def use_synthetic_config(self, content):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder, "synthetic.env")
        path.write_bytes(content)
        sys.modules["dotenv"].load_dotenv.side_effect = (
            lambda **options: real_load_dotenv(dotenv_path=path, **options)
        )
        self.create.return_value.output_text = "reply"

    def test_blank_environment_key_does_not_hide_config_file_key(self):
        self.use_synthetic_config(b"\xef\xbb\xbfOPENAI_API_KEY=synthetic-from-file\r\n")
        for blank in ("", " \t"):
            with self.subTest(blank=blank):
                os.environ["OPENAI_API_KEY"] = blank
                self.api.OpenAI.reset_mock()
                page_1.main()
                self.api.OpenAI.assert_called_once_with(api_key="synthetic-from-file")

    def test_environment_key_still_takes_precedence_over_config_file(self):
        self.use_synthetic_config(b"OPENAI_API_KEY=synthetic-from-file\r\n")
        os.environ["OPENAI_API_KEY"] = "synthetic-from-environment"
        page_1.main()
        self.api.OpenAI.assert_called_once_with(api_key="synthetic-from-environment")


class TimestampTests(unittest.TestCase):
    def test_valid_sqlite_timestamp_variants_are_displayed(self):
        expected = (
            datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
            .astimezone()
            .strftime("%Y-%m-%d %H:%M")
        )
        self.assertEqual(page_1.format_time("2026-01-01 00:00:00"), expected)
        for value in (
            "2026-01-01 00:00:00.123",
            "2026-01-01 00:00:00.123456",
            "2026-01-01T00:00:00",
            "2026-01-01 00:00",
            "2026-01-01 00:00:00Z",
            "2026-01-01 00:00:00+00:00",
            # An explicit offset must be honoured instead of being read as UTC.
            "2026-01-01 09:00:00+09:00",
            "2025-12-31T19:00:00.500-05:00",
        ):
            with self.subTest(value=value):
                self.assertEqual(page_1.format_time(value), expected)

    def test_unusable_timestamps_still_fall_back(self):
        for value in (None, 12345, b"2026-01-01 00:00:00", "", "bad date",
                      "2026-13-01 00:00:00", "2026-01-01 25:00:00"):
            with self.subTest(value=value):
                self.assertEqual(page_1.format_time(value), "시간 정보 없음")


class UploadedWorkbook(io.BytesIO):
    name = "synthetic.xlsx"


class ExcelReviewTests(unittest.TestCase):
    def run_page(self, rows):
        import openpyxl
        from streamlit.testing.v1 import AppTest

        # Streamlit logs its own column-type fallbacks; keep the test output quiet.
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

        workbook = openpyxl.Workbook()
        for row in rows:
            workbook.active.append(row)
        buffer = io.BytesIO()
        workbook.save(buffer)
        workbook.close()
        upload = UploadedWorkbook(buffer.getvalue())
        with patch("streamlit.file_uploader", return_value=upload):
            return AppTest.from_file(page_4.__file__, default_timeout=60).run()

    def test_numbers_beyond_64_bit_range_do_not_block_the_sheet(self):
        # Excel stores 1E+30 as a float; pandas reads whole floats back as Python ints.
        at = self.run_page([
            ["amount", "note", "label"],
            [1e30, -1e30, "a"],
            [1, "text", "b"],
            [2, 7, "c"],
        ])
        self.assertEqual([e.value for e in at.exception], [])
        self.assertEqual([e.value for e in at.error], [])
        self.assertEqual([m.value for m in at.metric], ["3", "3"])
        table, = at.dataframe
        self.assertEqual(table.value["amount"].tolist(), [1e30, 1.0, 2.0])
        self.assertEqual(table.value["label"].tolist(), ["a", "b", "c"])
