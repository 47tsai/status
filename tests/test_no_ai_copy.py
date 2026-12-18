"""Guard against AI-attribution / explanatory filler copy creeping back
into visible pages. Functional names are not banned; only phrases that
credit or explain the site as AI-made are.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN = [
    r"AI\s*生成",
    r"AI\s*產生",
    r"由\s*AI",
    r"AI\s*助手",
    r"AI\s*製作",
    r"人工智慧",
    r"這個控制台做什麼",
]

# Vendored design-system assets are pinned from chi-system, not site copy.
SKIP_DIRS = {"chi-system", ".git", "tests", "node_modules"}


def visible_files():
    for path in ROOT.rglob("*"):
        if path.suffix not in {".html", ".js"}:
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        yield path


class NoAiCopyTests(unittest.TestCase):
    def test_no_ai_attribution_copy_in_visible_pages(self):
        pattern = re.compile("|".join(FORBIDDEN))
        offenders = []
        for path in visible_files():
            text = path.read_text(encoding="utf-8", errors="ignore")
            for match in pattern.finditer(text):
                offenders.append(f"{path.relative_to(ROOT)}: {match.group(0)!r}")
        self.assertEqual(offenders, [])

    def test_console_intro_section_stays_removed(self):
        html = (ROOT / "action" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("console-intro", html)


if __name__ == "__main__":
    unittest.main()
