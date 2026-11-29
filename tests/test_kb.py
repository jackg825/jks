import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KB = os.path.join(ROOT, "herdr-plugin", "jstack", "lib", "jstack_kb.py")


class Kb(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jstack-kb-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = dict(os.environ, JSTACK_KB_DIR=os.path.join(self.tmp, "kb"), JSTACK_HOME=os.path.join(self.tmp, "home"))

    def kb(self, *args, body=None):
        return subprocess.run([sys.executable, KB, *args], input=body, env=self.env, capture_output=True, text=True)

    def search(self, query):
        r = self.kb("search", query, "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        return [n["id"] for n in json.loads(r.stdout)]

    def test_chinese_titles_get_distinct_ids(self):
        a = self.kb("add", "--title", "資料庫連線逾時", body="連線池太小。")
        b = self.kb("add", "--title", "快取失效", body="快取鍵沒有版本。")

        self.assertEqual((a.returncode, b.returncode), (0, 0), a.stderr + b.stderr)
        self.assertNotEqual(a.stdout.strip(), b.stdout.strip())
        self.assertRegex(a.stdout.strip(), r"^pitfall-note-[0-9a-f]{8}$")
        self.assertEqual(self.kb("add", "--title", "資料庫連線逾時", body="again").returncode, 5)

    def test_chinese_query_matches_a_substring_of_the_body(self):
        nid = self.kb("add", "--title", "重試設定", body="上傳檔案時連線池耗盡，要調大上限。").stdout.strip()
        self.kb("add", "--title", "快取失效", body="快取鍵沒有版本。")

        self.assertEqual(self.search("連線池"), [nid])

    def test_english_query_still_works(self):
        nid = self.kb("add", "--title", "Redis timeout on deploy", body="The redis client timeout is too short.").stdout.strip()
        self.kb("add", "--title", "快取失效", body="快取鍵沒有版本。")

        self.assertEqual(self.search("redis timeout"), [nid])


if __name__ == "__main__":
    unittest.main()
