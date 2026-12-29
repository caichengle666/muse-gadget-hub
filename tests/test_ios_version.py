import re
from pathlib import Path

import musegadget

ROOT = Path(__file__).resolve().parent.parent


def test_ios_marketing_version_matches_the_release_version():
    text = (ROOT / "ios" / "project.yml").read_text(encoding="utf-8")
    found = re.search(r'MARKETING_VERSION:\s*"([^"]+)"', text).group(1)
    assert found == musegadget.__version__
