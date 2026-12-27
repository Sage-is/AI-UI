"""Other companies deploy this software, so only the licence may name us. What a page
says about the running company comes from an admin's settings, or is not shown.

Static, over every source that draws something. `STAYS` is the whole list of places that
name our company or lead to an address of ours, each with its reason. A new one fails
here until it is taken out, or has a reason too. The software's own name, and links to
its source, are not company details: the AGPL asks for the source.
ROOTSTOCK_REPO points the check at another tree, for a teeth run.
"""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path

REPO = Path(os.environ.get("ROOTSTOCK_REPO") or Path(__file__).resolve().parents[6])
SRC, BACKEND = REPO / "app" / "src", REPO / "app" / "backend" / "sage_is_ai"
SUFFIXES = {".svelte", ".ts", ".js", ".py", ".html", ".md"}

COMPANY = re.compile(
    r"Startr LLC"
    r"|(?:https?:)?//(?:[\w-]+\.)*(?:sage\.is|sage\.education|startr\.cloud)\b"
    r"|[\w.+-]+@(?:[\w-]+\.)*(?:sage\.is|startr\.cloud)\b"
    r"|(?:x|twitter|linkedin|bsky|discord)\.(?:com|app|gg)/(?!api/)"
    r"|img\.shields\.io|github\.com/sponsors",
    re.I,
)

STAYS = {
    "src/lib/components/chat/Settings/About.svelte": "the copyright line of the licence",
    "src/lib/components/DevMissionReminderModal.svelte": "how to work on this software, for developers",
    "backend/pages/developer_panel.py": "how to work on this software, for developers",
    "src/lib/utils/community.ts": "the hub's default address; sharing is forced off, and COMMUNITY_HUB_URL sets it",
    "backend/config.py": "the same default, and CUSTOM_NAME's own service",
    "src/lib/components/common/QRCode.svelte": "a comment",
    "src/lib/components/setup/TrySageTutorial.svelte": "the hosted trial alone (ENABLE_TRY_SAGE)",
    "backend/utils/try_sage_seed.py": "the hosted trial's made-up people",
    "backend/utils/auth.py": "the licence server's address",
    "backend/routers/openai.py": "the header that names this software to a provider",
}


def places() -> dict[str, list[str]]:
    found = {}
    for name, root in (("src", SRC), ("backend", BACKEND)):
        for path in root.rglob("*"):
            inside = path.relative_to(root)
            skipped = {"vendor", "i18n", "rootstock", "data", "try_sage_agents", "sprigs"} & set(inside.parts)
            if path.suffix not in SUFFIXES or skipped or path.name.startswith("test_") or not path.is_file():
                continue
            hits = COMPANY.findall(path.read_text(encoding="utf-8", errors="replace"))
            if hits:
                found[f"{name}/{inside}"] = hits
    return found


class NoCompanyDetails(unittest.TestCase):
    def test_every_company_detail_has_a_reason(self):
        self.assertEqual({where: hits for where, hits in places().items() if where not in STAYS}, {})

    def test_about_names_us_in_the_copyright_line_alone(self):
        text = (SRC / "lib/components/chat/Settings/About.svelte").read_text(encoding="utf-8")
        self.assertEqual(COMPANY.findall(text), ["https://sage.is"])
        self.assertRegex(text, r"Copyright \(c\) [\d-]+ <a href=\"https://sage\.is\"")
        # What the licence asks for, and the upstream credits, stay.
        self.assertIn('href="https://github.com/Sage-is/AI-UI"', text)
        self.assertIn("GNU AFFERO GENERAL PUBLIC LICENSE", text)
        self.assertIn("{@html licenseTableHtml}", text)
        self.assertIn("open-webui/open-webui", (SRC / "lib/data/licenseData.ts").read_text(encoding="utf-8"))

    def test_no_reason_outlives_its_place(self):
        self.assertEqual(sorted(set(STAYS) - set(places())), [])


if __name__ == "__main__":
    unittest.main()
