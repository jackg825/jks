import os
import re
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_gates import JSTACK, PLUGIN, ROOT, Base, sh  # noqa: E402

import overview  # noqa: E402
from overview_data import Store  # noqa: E402

OLD = "check the parser first"
MAIN_JS = os.path.join(ROOT, "herdr-app", "mods", "jstack-centre", "main.js")


class NoteEditing(Base):
    def ticket(self):
        p = self.project()
        sh([sys.executable, os.path.join(PLUGIN, "lib", "jstack_state.py"), "task", "add", "--project", "proj",
            "--task", "T-1", "--repo-dir", p.repo], p.repo, p.env)
        p.jstack("note", "T-1", OLD)
        return p

    def note(self, p):
        return p.rows("SELECT note FROM tasks WHERE task='T-1'")[0]["note"]

    def test_overview_prompt_saves_the_edited_note_without_repeating_it(self):
        p = self.ticket()
        before = self.note(p)
        row = p.rows("SELECT * FROM tasks WHERE task='T-1'")[0]
        store = Store(os.path.join(p.home, "state.db"))
        self.addCleanup(lambda: store.db and store.db.close())
        app = overview.App(store, repo=p.repo)
        app.current = lambda: row

        with mock.patch.dict(os.environ, p.env, clear=True):
            app.act("note")
            prefilled = app.inp["buf"]
            for k in " then the lexer":
                app.handle_input(k)
            app.handle_input("enter")

        self.assertEqual(prefilled, before)
        self.assertEqual(self.note(p), before + " then the lexer")
        self.assertEqual(self.note(p).count(OLD), 1)

    def test_panel_note_command_leaves_the_edited_text(self):
        p = self.ticket()
        edited = self.note(p) + "\nalso the lexer"
        with open(MAIN_JS) as f:
            src = f.read()
        literal = re.search(r'm\.kind === "note"\).*?this\.act\(cx, \[([^\]]*)\]', src).group(1)
        values = {"m.row.ref": "proj/T-1", "text": edited}
        args = [t.strip('"') if t.startswith('"') else values[t] for t in (x.strip() for x in literal.split(","))]

        r = subprocess.run(JSTACK + args, cwd=p.repo, env=p.env, capture_output=True, text=True)

        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.note(p), edited)
        self.assertEqual(self.note(p).count(OLD), 1)

    def test_command_line_note_adds_to_the_existing_note(self):
        p = self.ticket()

        p.jstack("note", "T-1", "and the lexer")

        note = self.note(p)
        self.assertRegex(note, r"^## .+\n" + OLD + r"\n\n## .+\nand the lexer$")

    def test_unknown_third_argument_is_refused(self):
        p = self.ticket()

        r = subprocess.run(JSTACK + ["note", "T-1", "x", "--bogus"], cwd=p.repo, env=p.env,
                           capture_output=True, text=True)

        self.assertEqual(r.returncode, 2)
        self.assertIn("usage: jstack note", r.stderr)
        self.assertEqual(self.note(p).count("\n## "), 0)


if __name__ == "__main__":
    unittest.main()
