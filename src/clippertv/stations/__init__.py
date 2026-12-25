"""Stations: where Clipper's location strings are, and how far apart.

Reference data built from public feeds (GTFS for BART, Caltrain and the
ferries, GBFS for Bay Wheels) by ``clippertv-stations refresh`` and checked in
under ``data/``. Code reads the files (``reference.py``); the database holds no
copy. The rebuild tags each boarding with the stations it started and ended at
(``aliases.Resolver``) and their published fare.

Sources: BART, Caltrain (Trillium), San Francisco Bay Ferry and Golden Gate
Transit GTFS, and Lyft's Bay Wheels GBFS feed, each under its publisher's
open-data terms.
"""
