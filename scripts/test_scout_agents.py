"""Offline role generation and safety regressions (Python 3.11+)."""
import unittest
from pathlib import Path
import tomllib
from scout_agents import ROOT, outputs

class AgentsTest(unittest.TestCase):
    def test_committed_outputs(self):
        expected = outputs(ROOT)
        self.assertEqual(len(expected), 12)
        for p, content in expected.items():
            self.assertEqual((ROOT / p).read_bytes(), content.encode("utf-8"), str(p))
            if p.suffix == ".toml":
                data = tomllib.loads(content)
                self.assertEqual(data["name"], p.stem)
                self.assertEqual(data["sandbox_mode"], "read-only")
                self.assertIn("INVALID_BRIEF", data["developer_instructions"])
            else:
                self.assertIn("disallowedTools: Write, Edit, NotebookEdit", content)
    def test_role_parity(self):
        expected = outputs(ROOT)
        for p, content in expected.items():
            if p.suffix == ".toml":
                body = tomllib.loads(content)["developer_instructions"]
                md = expected[Path("agents") / (p.stem + ".md")]
                self.assertEqual(md.split("---\n", 2)[2].lstrip("\n"), body)
    def test_original_search_safety(self):
        d = outputs(ROOT)
        self.assertIn("429", d[Path("agents/sle-community.md")])
        self.assertIn("不下載全文", d[Path("agents/sle-lit-light.md")])
        self.assertIn("VIDEO_UNAVAILABLE", d[Path("agents/sle-video.md")])

if __name__ == "__main__":
    unittest.main()
