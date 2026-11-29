import glob
import json
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE = os.path.join(ROOT, "project-template", ".jstack", "settings")
OWN = os.path.join(ROOT, ".jstack", "settings")


def load(path):
    with open(path) as f:
        return json.load(f)


def allowed(path):
    return load(path).get("permissions", {}).get("allow", [])


def chmod_entries(path):
    return [e for e in allowed(path) if "chmod" in e]


class TemplateSettings(unittest.TestCase):
    def test_template_claude_worker_allows_chmod_like_jstack(self):
        own = chmod_entries(os.path.join(OWN, "claude-worker.json"))

        template = chmod_entries(os.path.join(TEMPLATE, "claude-worker.json"))

        self.assertEqual(own, ["Bash(chmod +x:*)"])
        self.assertEqual(template, own)

    def test_other_template_roles_do_not_allow_chmod(self):
        others = [p for p in glob.glob(os.path.join(TEMPLATE, "*.json")) if os.path.basename(p) != "claude-worker.json"]

        leaks = [os.path.basename(p) for p in others if chmod_entries(p)]

        self.assertEqual(len(others), 11)
        self.assertEqual(leaks, [])

    def test_every_template_settings_file_is_valid_json(self):
        paths = glob.glob(os.path.join(TEMPLATE, "*.json"))

        parsed = [load(p) for p in paths]

        self.assertEqual(len(parsed), 12)
        self.assertTrue(all(isinstance(d.get("permissions"), dict) for d in parsed))


if __name__ == "__main__":
    unittest.main()
