import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import database as db


def temporary_db(case):
    fd, path = tempfile.mkstemp(dir=Path(__file__).parent, suffix=".sqlite")
    os.close(fd)
    case.addCleanup(os.unlink, path)
    case.enterContext(patch.object(db, "DB_PATH", path))
    db.init_db()


class DatabaseTests(unittest.TestCase):
    def test_boolean_id_cannot_target_first_room(self):
        rid = db.create_chat_room("first")
        db.add_message(rid, "user", "keep")
        for operation, args in (
            (db.get_messages, ()), (db.add_message, ("user", "wrong")),
            (db.clear_messages, ()), (db.delete_chat_room, ()),
        ):
            with self.subTest(operation=operation.__name__), self.assertRaises(ValueError):
                operation(True, *args)
        self.assertEqual([m["content"] for m in db.get_messages(rid)], ["keep"])

    def test_binary_model_is_not_stored_as_blob(self):
        rid = db.create_chat_room("room")
        with self.assertRaises(ValueError):
            db.add_message(rid, "assistant", "answer", b"\xff")
        self.assertEqual(db.get_messages(rid), [])

    def test_concurrent_model_migration(self):
        rid = db.create_chat_room("old")
        db.add_message(rid, "user", "kept")
        with closing(db.get_connection()) as conn, conn:
            conn.execute("ALTER TABLE message DROP COLUMN model")

        # Another session finishes migration after the first schema inspection.
        connect = db.get_connection
        migrated = []
        with closing(connect()) as first:
            def interleave(sql):
                if sql.startswith("ALTER TABLE"):
                    with closing(connect()) as other, other:
                        other.execute("ALTER TABLE message ADD COLUMN model TEXT")
                    migrated.append(True)

            first.set_trace_callback(interleave)
            with patch.object(db, "get_connection", return_value=first):
                db.init_db()
        self.assertEqual(migrated, [True])
        row, = db.get_messages(rid)
        self.assertEqual((row["content"], row["model"]), ("kept", None))

    def test_read_only_migration_still_raises(self):
        with closing(db.get_connection()) as conn, conn:
            conn.execute("ALTER TABLE message DROP COLUMN model")
        first = db.get_connection()
        first.execute("PRAGMA query_only = ON")
        with patch.object(db, "get_connection", return_value=first):
            with self.assertRaises(sqlite3.OperationalError):
                db.init_db()

    def test_binary_message_cannot_poison_chat_history(self):
        rid = db.create_chat_room("room")
        with self.assertRaises(ValueError):
            db.add_message(rid, "user", b"binary")
        self.assertEqual(db.get_messages(rid), [])

    def test_mixed_case_legacy_columns_keep_public_keys(self):
        rid = db.create_chat_room("legacy")
        db.add_message(rid, "user", "hello")
        with closing(db.get_connection()) as conn, conn:
            for table, columns in (
                ("chat_room", ("id", "name", "create_date")),
                ("message", ("id", "role", "content", "create_date")),
            ):
                for column in columns:
                    conn.execute(f"ALTER TABLE {table} RENAME COLUMN {column} TO {column.upper()}")
        db.init_db()
        room, = db.get_chat_rooms()
        message, = db.get_messages(rid)
        self.assertEqual(set(room), {"id", "name", "create_date"})
        self.assertEqual(set(message), {"id", "role", "content", "model", "create_date"})

    def test_invalid_utf8_text_does_not_block_history(self):
        rid = db.create_chat_room("room")
        db.add_message(rid, "user", "original")
        with closing(db.get_connection()) as conn, conn:
            conn.execute("UPDATE message SET content = CAST(X'61FF62' AS TEXT)")
        db.add_message(rid, "assistant", "intact")
        self.assertEqual([m["content"] for m in db.get_messages(rid)], ["a\ufffdb", "intact"])
        with closing(db.get_connection()) as conn:
            self.assertEqual(conn.execute("SELECT hex(content) FROM message ORDER BY id").fetchone()[0],
                             "61FF62")

    def setUp(self):
        temporary_db(self)

    def test_blank_room(self):
        for name in ("", " \t\n", "\u3000"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                db.create_chat_room(name)
        self.assertEqual(db.get_chat_rooms(), [])

    def test_role_and_missing_room(self):
        rid = db.create_chat_room("room")
        with self.assertRaises(ValueError):
            db.add_message(rid, "typo", "lost from history")
        for missing in (None, rid + 1):
            with self.assertRaises(sqlite3.IntegrityError):
                db.add_message(missing, "user", "orphan")
            db.clear_messages(missing)
            db.delete_chat_room(missing)
            self.assertEqual(db.get_messages(missing), [])
        self.assertEqual(db.get_messages(rid), [])
        self.assertEqual(len(db.get_chat_rooms()), 1)

    def test_order_unicode_and_bound_parameters(self):
        name = "한글 🐈 ' ; DROP TABLE message; --"
        rid = db.create_chat_room(name)
        db.create_chat_room("A")
        self.assertEqual([r["name"] for r in db.get_chat_rooms()], [name, "A"])
        contents = [name, "  e\u0301\n漢字  ", "A"]
        for content in contents:
            db.add_message(rid, "user", content)
        with closing(db.get_connection()) as conn, conn:
            conn.execute("UPDATE message SET create_date = '2026-01-01 00:00:00'")
        self.assertEqual([m["content"] for m in db.get_messages(rid)], contents)

    def test_cascade_and_clear_are_scoped(self):
        a, b = [db.create_chat_room("same") for _ in range(2)]
        for rid in (a, b):
            db.add_message(rid, "assistant", "reply", "model")
        db.delete_chat_room(a)
        self.assertEqual(db.get_messages(a), [])
        self.assertEqual(db.get_messages(b)[0]["model"], "model")
        db.clear_messages(b)
        self.assertEqual(db.get_messages(b), [])
        self.assertEqual([r["id"] for r in db.get_chat_rooms()], [b])

    def test_old_schema_migrates_once(self):
        rid = db.create_chat_room("old")
        db.add_message(rid, "user", "kept")
        with closing(db.get_connection()) as conn, conn:
            conn.execute("ALTER TABLE message DROP COLUMN model")
        db.init_db()
        db.init_db()
        row, = db.get_messages(rid)
        self.assertEqual((row["content"], row["model"]), ("kept", None))

    def test_existing_uppercase_model_column_survives_startup(self):
        rid = db.create_chat_room("legacy")
        db.add_message(rid, "assistant", "reply", "old-model")
        with closing(db.get_connection()) as conn, conn:
            conn.execute("ALTER TABLE message RENAME COLUMN model TO MODEL")
        db.init_db()
        db.add_message(rid, "assistant", "next", "new-model")
        self.assertEqual([row["model"] for row in db.get_messages(rid)],
                         ["old-model", "new-model"])

    def test_connections_closed_even_on_failure(self):
        opened = []
        connect = db.get_connection

        def track():
            opened.append(connect())
            return opened[-1]

        with patch.object(db, "get_connection", track):
            db.init_db()
            rid = db.create_chat_room("room")
            db.get_chat_rooms()
            db.add_message(rid, "user", "question")
            db.get_messages(rid)
            db.clear_messages(rid)
            db.delete_chat_room(rid)
            with self.assertRaises(sqlite3.IntegrityError):
                db.add_message(rid, "user", "orphan")
        for conn in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

    def test_setup_failure_closes_connection(self):
        with patch.object(sqlite3, "connect") as connect:
            connect.return_value.execute.side_effect = sqlite3.OperationalError
            with self.assertRaises(sqlite3.OperationalError):
                db.get_connection()
            connect.return_value.close.assert_called_once()
