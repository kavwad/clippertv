"""The Bay illustration is generated, and gives every system a turn."""

import runpy
from pathlib import Path

from clippertv.web.auth_routes import SYSTEMS

SCRIPT = Path(__file__).parents[2] / "scripts" / "build_bay_scene.py"


def test_the_page_has_what_the_script_draws():
    drawn = runpy.run_path(str(SCRIPT))
    assert drawn["OUT"].read_text() == drawn["scene"]()


def test_every_bus_and_train_system_is_in_the_parade():
    parade = " ".join(runpy.run_path(str(SCRIPT))["PARADE"])
    on_land = [s for s in SYSTEMS if "Ferry" not in s and s != "Lyft Bike"]
    assert [s for s in on_land if s not in parade] == []
