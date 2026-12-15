# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

import re
from pathlib import Path

TRIX = Path(__file__).parent.parent / "calendarorga" / "static" / "vendor" / "trix"


def test_vendored_trix_matches_the_version_file():
    """Renovate bumps VERSION; the files must follow (`mise run update-trix`)."""
    wanted = (TRIX / "VERSION").read_text().strip()
    header = (TRIX / "trix.umd.min.js").read_text()[:200]
    found = re.search(r"Trix (\d+\.\d+\.\d+)", header)
    assert found, "no version in the header of trix.umd.min.js"
    assert found.group(1) == wanted, (
        "run `mise run update-trix`, then check the editor in a browser"
    )
