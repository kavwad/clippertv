"""The Bay illustration is generated: change the script, not the page."""

import runpy
from pathlib import Path

SCRIPT = Path(__file__).parents[2] / "scripts" / "build_bay_scene.py"


def test_the_page_has_what_the_script_draws():
    drawn = runpy.run_path(str(SCRIPT))
    assert drawn["OUT"].read_text() == drawn["scene"]()
