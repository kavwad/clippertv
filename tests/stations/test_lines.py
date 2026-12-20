from clippertv.stations.lines import Line, clean_name, lines_between, merge


def test_clean_name():
    assert clean_name("Muni", "7", "HAIGHT-NORIEGA") == "Haight/Noriega"
    assert clean_name("Muni", "M", "M OCEAN VIEW") == "Ocean View"
    assert clean_name("Muni", "44", "O'SHAUGHNESSY") == "O'Shaughnessy"
    assert clean_name("Muni", "714", "BART EARLY BIRD") == "BART Early Bird"
    assert clean_name("Muni", "18", "46TH AVENUE") == "46th Avenue"
    assert clean_name("Petaluma Transit", "2", "Route 2") == ""
    assert clean_name("AC Transit", "NX", "Grand Lake - Laurel") == (
        "Grand Lake - Laurel"
    )


def test_counted():
    assert Line("Muni", "7", "Haight/Noriega").counted
    assert not Line("Muni", "LBUS", "Taraval Bus").counted
    assert not Line("Muni", "E", "Embarcadero", active=False).counted
    assert not Line("SamTrans", "51", "Foster City - Hillsdale HS").counted


def test_merge_keeps_dropped_lines_inactive():
    old = [Line("Muni", "E", "Embarcadero"), Line("VTA", "22", "El Camino")]
    fresh = {"Muni": [Line("Muni", "7", "Haight/Noriega")]}
    out = {(ln.operator, ln.code): ln for ln in merge(old, fresh)}
    assert out[("Muni", "7")].active
    assert not out[("Muni", "E")].active  # dropped from Muni's feed
    assert out[("VTA", "22")].active  # VTA wasn't refreshed


def test_lines_between():
    red, yellow = lines_between("bart:CIVC", "bart:SFIA")
    assert (red.line, red.text, red.dark_text) == ("Red", "R", False)
    assert (yellow.line, yellow.text, yellow.dark_text) == ("Yellow", "Y", True)
    assert lines_between("bart:CIVC", "nowhere:X") == []


def test_ferry_badge_text():
    from clippertv.stations.lines import _badge_text

    assert _badge_text("Oakland & Alameda") == "OA"
    assert _badge_text("South San Francisco") == "SSF"
    assert _badge_text("Vallejo") == "V"
