import os
import sys
import unittest
from contextlib import closing
from unittest.mock import MagicMock, patch

import database as db
import page_1
import page_4
from tests.test_database import temporary_db


class StopPage(Exception):
    pass


class ChatTests(unittest.TestCase):
    def test_unreadable_config_stops_before_chat(self):
        sys.modules["dotenv"].load_dotenv.side_effect = PermissionError(
            13, "Access denied", r"C:\private\config"
        )
        with self.assertRaises(StopPage):
            page_1.main()
        self.assertIn(".env", self.st.error.call_args.args[0])
        self.assertNotIn("private", self.st.error.call_args.args[0])
        self.api.OpenAI.assert_not_called()

    def test_bom_prefixed_config_loads_first_key(self):
        del os.environ["OPENAI_API_KEY"]
        data = b"\xef\xbb\xbfOPENAI_API_KEY=synthetic-bom\r\n"

        def load_config(encoding="utf-8"):
            key, value = data.decode(encoding).splitlines()[0].split("=", 1)
            os.environ[key] = value

        sys.modules["dotenv"].load_dotenv.side_effect = load_config
        self.create.return_value.output_text = "reply"
        page_1.main()
        self.api.OpenAI.assert_called_once_with(api_key="synthetic-bom")

    def test_invalid_utf8_config_stops_without_exposing_content(self):
        data = b"private-value\xff"
        sys.modules["dotenv"].load_dotenv.side_effect = UnicodeDecodeError(
            "utf-8", data, len(data) - 1, len(data), "invalid byte"
        )
        with self.assertRaises(StopPage):
            page_1.main()
        self.assertIn("UTF-8", self.st.error.call_args.args[0])
        self.assertNotIn("private-value", self.st.error.call_args.args[0])
        self.api.OpenAI.assert_not_called()

    def test_unpaired_surrogate_reply_is_recorded_as_failure(self):
        self.create.return_value.output_text = "bad\ud800reply"
        self.check_failure()

    def test_unpaired_surrogate_in_error_preserves_readable_detail(self):
        self.create.side_effect = RuntimeError("bad path \udcff")
        self.check_failure()
        self.assertIn("bad path", self.st.error.call_args.args[0])

    def test_client_receives_trimmed_key(self):
        os.environ["OPENAI_API_KEY"] = "  synthetic-key\r\n"
        self.create.return_value.output_text = "reply"
        page_1.main()
        self.api.OpenAI.assert_called_once_with(api_key="synthetic-key")

    def test_binary_reply_is_recorded_as_failure(self):
        self.create.return_value.output_text = b"invalid"
        self.check_failure()

    def test_binary_legacy_content_does_not_break_request_serialization(self):
        import json

        rid = db.create_chat_room("legacy")
        with closing(db.get_connection()) as conn, conn:
            conn.execute("INSERT INTO message (chat_room_id, role, content) VALUES (?, 'user', X'FF')",
                         (rid,))
        db.add_message(rid, "assistant", "valid")
        self.create.return_value.output_text = "reply"
        page_1.main()
        history = self.create.call_args.kwargs["input"]
        json.dumps(history)
        self.assertEqual([m["content"] for m in history], ["valid", "  question  "])

    def setUp(self):
        temporary_db(self)
        self.st = st = MagicMock()
        st.stop.side_effect = StopPage
        st.rerun.side_effect = StopPage
        st.button.return_value = False
        st.selectbox.return_value = "test-model"
        st.radio.side_effect = lambda label, ids, index, **kw: ids[index]
        st.session_state.__contains__.return_value = True
        st.session_state.current_room_id = 999
        st.chat_input.return_value = "  question  "
        self.api = MagicMock()
        self.create = self.api.OpenAI.return_value.__enter__.return_value.responses.create
        self.enterContext(patch.dict(sys.modules, {
            "streamlit": st, "openai": self.api, "dotenv": MagicMock(),
        }))
        self.enterContext(patch.dict(os.environ, OPENAI_API_KEY="synthetic"))

    def test_missing_key_stops_before_chat(self):
        del os.environ["OPENAI_API_KEY"]
        with self.assertRaises(StopPage):
            page_1.main()
        self.st.error.assert_called_once()
        self.assertIn("OPENAI_API_KEY", self.st.error.call_args.args[0])
        self.st.chat_input.assert_not_called()
        self.api.OpenAI.assert_not_called()

    def test_whitespace_key_stops_before_chat(self):
        os.environ["OPENAI_API_KEY"] = " \t "
        self.st.chat_input.return_value = None
        with self.assertRaises(StopPage):
            page_1.main()
        self.st.error.assert_called_once()
        self.st.chat_input.assert_not_called()
        self.api.OpenAI.assert_not_called()

    def test_invalid_timestamp_does_not_hide_history(self):
        rid = db.create_chat_room("one")
        db.add_message(rid, "user", "first")
        db.add_message(rid, "assistant", "second")
        with closing(db.get_connection()) as conn, conn:
            conn.execute("UPDATE message SET create_date = 'bad date' WHERE role = 'user'")
        self.st.chat_input.return_value = None
        page_1.main()
        self.st.caption.assert_any_call("시간 정보 없음")
        self.assertEqual([c.args[0] for c in self.st.markdown.call_args_list],
                         ["first", "second"])

    def test_literal_room_name_matches_generated_label(self):
        first = db.create_chat_room("same")
        db.create_chat_room("same")
        db.create_chat_room(f"same (#{first})")
        self.st.chat_input.return_value = None
        page_1.main()
        radio = self.st.radio.call_args
        labels = [radio.kwargs["format_func"](rid) for rid in radio.args[1]]
        self.assertEqual(len(set(labels)), len(labels))

    def test_blank_prompt_and_stale_selection(self):
        self.st.chat_input.return_value = " \n\t"
        page_1.main()
        room, = db.get_chat_rooms()
        self.assertEqual(room["name"], page_1.DEFAULT_ROOM_NAME)
        self.assertEqual(self.st.session_state.current_room_id, room["id"])
        self.assertEqual(db.get_messages(room["id"]), [])
        self.api.OpenAI.assert_not_called()
        self.assertTrue(self.st.button.call_args.kwargs["disabled"])

    def test_duplicate_default_name_does_not_lock_second_room(self):
        db.create_chat_room(page_1.DEFAULT_ROOM_NAME)
        self.st.session_state.current_room_id = db.create_chat_room(page_1.DEFAULT_ROOM_NAME)
        self.st.chat_input.return_value = None
        page_1.main()
        self.assertFalse(self.st.button.call_args.kwargs["disabled"])
        labels = self.st.radio.call_args.kwargs["format_func"]
        first, second = self.st.radio.call_args.args[1]
        self.assertNotEqual(labels(first), labels(second))

    def test_blank_room_warning(self):
        self.st.text_input.return_value = "  \t"
        self.st.button.side_effect = [True, False, False]
        self.st.chat_input.return_value = None
        page_1.main()
        self.st.warning.assert_called_once()
        self.assertEqual(len(db.get_chat_rooms()), 1)

    def test_history_and_model(self):
        rid = db.create_chat_room("one")
        db.add_message(rid, "assistant", "old")
        db.add_message(rid, "error", "excluded")
        db.add_message(db.create_chat_room("two"), "user", "private")
        self.create.return_value.output_text = "reply"
        page_1.main()
        self.create.assert_called_once_with(model="test-model", input=[
            {"role": "assistant", "content": "old"},
            {"role": "user", "content": "  question  "},
        ])
        row = db.get_messages(rid)[-1]
        self.assertEqual((row["role"], row["content"], row["model"]),
                         ("assistant", "reply", "test-model"))
        self.api.OpenAI.return_value.__exit__.assert_called_once()

    def check_failure(self):
        with self.assertRaises(StopPage):
            page_1.main()
        user, error = db.get_messages(self.st.session_state.current_room_id)
        self.assertEqual(user["content"], "  question  ")
        self.assertEqual((error["role"], error["model"]), ("error", "test-model"))
        self.st.error.assert_called_once_with(error["content"])

    def test_client_initialization_failure_preserves_prompt(self):
        self.api.OpenAI.side_effect = RuntimeError("client unavailable")
        self.check_failure()
        self.create.assert_not_called()
        self.assertIn("client unavailable", self.st.error.call_args.args[0])

    def test_api_key_in_exception_is_not_displayed_or_saved(self):
        key = "sk-synthetic-test-only"
        os.environ["OPENAI_API_KEY"] = key
        self.create.side_effect = RuntimeError(f"Invalid header: Bearer {key}")
        self.check_failure()
        displayed = self.st.error.call_args.args[0]
        self.assertNotIn(key, displayed)
        self.assertIn("Invalid header", displayed)

    def test_failed_request(self):
        self.create.side_effect = RuntimeError("offline")
        self.check_failure()
        self.api.OpenAI.return_value.__exit__.assert_called_once()

    def test_no_text_in_response(self):
        self.create.return_value.output_text = "   "
        self.check_failure()


class ExcelTests(unittest.TestCase):
    def test_unencodable_workbook_error_can_be_displayed(self):
        st, pd = MagicMock(), MagicMock()
        st.stop.side_effect = StopPage
        st.error.side_effect = lambda text: text.encode("utf-8")
        pd.ExcelFile.side_effect = ValueError("bad filename \udcff")
        with patch.dict(sys.modules, {"streamlit": st, "pandas": pd}):
            with self.assertRaises(StopPage):
                page_4.main()
        self.assertIn("bad filename", st.error.call_args.args[0])

    def test_table_conversion_failure_reports_error_after_closing(self):
        st, pd = MagicMock(), MagicMock()
        st.stop.side_effect = StopPage
        st.columns.return_value = (MagicMock(), MagicMock())
        pd.ExcelFile.return_value.sheet_names = ["Sheet1"]
        pd.read_excel.return_value.empty = False
        st.dataframe.side_effect = OverflowError("Python int too large to convert to C long")
        with patch.dict(sys.modules, {"streamlit": st, "pandas": pd}):
            with self.assertRaises(StopPage):
                page_4.main()
        st.error.assert_called_once()
        pd.ExcelFile.return_value.__exit__.assert_called_once()

    def test_unreadable_sheet_list_closes_and_reports_error(self):
        from unittest.mock import PropertyMock

        st, pd = MagicMock(), MagicMock()
        st.stop.side_effect = StopPage
        workbook = pd.ExcelFile.return_value
        type(workbook).sheet_names = PropertyMock(side_effect=ValueError("bad metadata"))
        with patch.dict(sys.modules, {"streamlit": st, "pandas": pd}):
            with self.assertRaises(StopPage):
                page_4.main()
        st.error.assert_called_once()
        st.selectbox.assert_not_called()
        workbook.__exit__.assert_called_once()

    def test_no_worksheets_closes_without_reading(self):
        st, pd = MagicMock(), MagicMock()
        st.stop.side_effect = StopPage
        pd.ExcelFile.return_value.sheet_names = []
        with patch.dict(sys.modules, {"streamlit": st, "pandas": pd}):
            with self.assertRaises(StopPage):
                page_4.main()
        st.warning.assert_called_once()
        st.selectbox.assert_not_called()
        pd.read_excel.assert_not_called()
        pd.ExcelFile.return_value.__exit__.assert_called_once()

    def test_workbook_closes_on_success_and_read_failure(self):
        for failure in (None, ValueError("bad sheet")):
            st, pd = MagicMock(), MagicMock()
            st.stop.side_effect = StopPage
            st.columns.return_value = (MagicMock(), MagicMock())
            pd.ExcelFile.return_value.sheet_names = ["Sheet1"]
            pd.read_excel.side_effect = failure
            with patch.dict(sys.modules, {"streamlit": st, "pandas": pd}):
                if failure:
                    with self.assertRaises(StopPage):
                        page_4.main()
                    st.error.assert_called_once()
                else:
                    page_4.main()
                pd.ExcelFile.return_value.__exit__.assert_called_once()
