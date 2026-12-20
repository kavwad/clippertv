"""Domain objects for the ClipperTV data pipeline."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class AggregateBucket:
    """A single cell in an aggregation: period × category → value."""

    period: str  # "2026-03", "2026", etc.
    category: str
    count: int  # boardings
    total_fare: float  # spend: fares + passes + adjustments
    journeys: int = 0


@dataclass(frozen=True)
class RiderSummary:
    """Summary statistics for a rider over a time range."""

    trips_this_month: int
    cost_this_month: float
    trip_diff: int
    trip_diff_text: str
    cost_diff: float
    cost_diff_text: str
    most_used_mode: str
    most_recent_date: str


@dataclass(frozen=True)
class ComparisonPoint:
    """Single data point in a cross-rider comparison."""

    period: str
    rider_name: str
    count: int


@dataclass(frozen=True)
class Ride:
    """One boarding, as the rides feed lists it."""

    id: int
    account_number: str
    ts: datetime  # local time; midnight for a ride entered by hand
    operator: str
    mode: str
    location: str | None
    end_location: str | None
    route: str | None
    fare: float
    source: str  # csv | statement | monthly | manual | bankcard | lyft
    journey: int
    transfer: bool  # not the first boarding of its journey
    # an earlier boarding of the same journey was on this operator
    operator_seen: bool = False
    fare_estimated: bool = False  # a Lyft Bike ride with no receipt


@dataclass(frozen=True)
class Purchase:
    """A pass bought or a statement adjustment (reloads are not listed)."""

    account_number: str
    ts: datetime
    kind: str  # pass | adjustment
    product: str
    amount: float
    category: str
