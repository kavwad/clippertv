"""Settings offers category chips from the rider's own rides."""

from clippertv.web.settings_routes import category_choices


def test_settings_offers_the_riders_own_categories():
    # A rider's own operator gets a chip even without a preset color.
    assert category_choices({"BART", "County Connection", "Other"}, None) == [
        "BART",
        "County Connection",
    ]
    # Chosen earlier but not ridden lately: still offered.
    assert category_choices({"BART"}, ["Caltrain"]) == ["BART", "Caltrain"]
    # No rides yet: the defaults.
    assert "Muni Bus" in category_choices(set(), None)
