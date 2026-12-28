import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import peek


class PreviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / "данные теста.txt"

    def preview(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            peek.main(list(map(str, args)))
        return output.getvalue().splitlines()

    def test_limit_and_continuation(self):
        self.file.write_text("a\nb\nc\nd\n", encoding="utf-8-sig")
        self.assertEqual(self.preview("read", self.file, "-n", 2), ["1 a", "2 b", "[more: -s 3]"])
        self.assertEqual(self.preview("read", self.file, "-n", 2, "-s", 3), ["3 c", "4 d"])
        self.assertEqual(self.preview("read", self.file, "-s", 5), ["[end]"])

    def test_budget_and_long_lines(self):
        with patch("sys.stdin", io.StringIO(("я" * 800 + "\n") * 50)):
            rows = self.preview("read", "-", "-n", 50, "-b", 500)
        self.assertLessEqual(len("\n".join(rows)), 500)
        self.assertTrue(rows[0].endswith("…"))
        self.assertEqual(rows[-1], f"[more: -s {len(rows)}]")

    def test_search_unicode_column_and_read(self):
        self.file.write_text("ю" * 400 + "[abc]" + "ж" * 200, encoding="utf-8")
        rows = self.preview("find", "[abc]", self.root, "-F", "-g", "*.txt")
        self.assertIn(":1:401 ", rows[0])
        self.assertIn("[abc]", rows[0])
        self.assertIn("[abc]", self.preview("read", self.file, "-c", 401)[0])
        self.assertEqual(self.preview("find", "absent", self.root), ["[no rows]"])

    def test_search_multiple_pages(self):
        self.file.write_text("alpha\nbeta\nalpha2\nalpha3\n", encoding="utf-8")
        self.assertEqual(self.preview("find", "alpha", self.file, "-n", 1)[-1], "[more: -s 2]")
        tail = self.preview("find", "alpha", self.file, "-s", 2)
        self.assertEqual(len(tail), 2)
        self.assertIn(":3:1 alpha2", tail[0])

    def test_json_subtree(self):
        self.file.write_text(json.dumps({"a.b": [{"текст": "мир\n!"}]}), encoding="utf-8-sig")
        self.assertEqual(self.preview("json", self.file), ['"a.b" <list 1>'])
        self.assertEqual(self.preview("json", self.file, "a.b", 0), ['"текст" "мир\\n!"'])
        with self.assertRaises(KeyError):
            self.preview("json", self.file, "missing")

    def test_read_only_sql_and_pagination(self):
        db = self.root / "тест #1.sqlite"
        with contextlib.closing(sqlite3.connect(db)) as conn:
            conn.executescript("CREATE TABLE t(id INTEGER); INSERT INTO t VALUES (1),(2);")
        original = db.read_bytes()
        self.assertEqual(self.preview("sql", db, "SELECT * FROM t ORDER BY id", "-n", 1),
                         ["id=1", "[more: -s 2]"])
        self.assertIn('name="id"', self.preview("sql", db, "PRAGMA table_info(t)")[0])
        missing = self.root / "other.sqlite"
        for sql in ("DELETE FROM t", "PRAGMA query_only=OFF", "PRAGMA journal_mode=off",
                    f"ATTACH '{missing.as_posix()}' AS extra", "SELECT 1; DROP TABLE t"):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.Error):
                self.preview("sql", db, sql)
        with self.assertRaises(FileNotFoundError):
            self.preview("sql", missing, "SELECT 1")
        self.assertFalse(missing.exists())
        self.assertEqual(db.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
