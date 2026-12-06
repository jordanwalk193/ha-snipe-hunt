"""Sensors for Snipe Hunt."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import SnipeHuntConfigEntry
from .entity import SnipeHuntEntity

Data = dict[str, Any]
MEASUREMENT = SensorStateClass.MEASUREMENT
DIAGNOSTIC = EntityCategory.DIAGNOSTIC


@dataclass(frozen=True, kw_only=True)
class SnipeHuntSensor(SensorEntityDescription):
    """A sensor and where its value comes from in the snapshot."""

    value: Callable[[Data], Any]
    attrs: Callable[[Data], dict[str, Any]] | None = None


def _when(text: str | None) -> datetime | None:
    return dt_util.parse_datetime(text) if text else None


def _gixen(data: Data) -> Data:
    """The Gixen list, or nothing when it is off or has never been read."""
    gixen = data.get("gixen") or {}
    return gixen if gixen.get("available") else {}


TIER_RANK = {"fire": 0, "green": 1}
EDGES = ("mispriced", "hidden", "sleeper")   # why a pick slipped through the cracks


def _saved(pick: Data) -> float:
    """Dollars under the going rate, paying the max on an auction or the asking price."""
    if pick.get("value") is None:
        return 0.0
    pay = pick.get("max") if pick.get("is_auction") else pick.get("price")
    shipping = pick.get("shipping")
    return pick["value"] - ((pay or 0) + (5 if shipping is None else shipping))


def _top_pick(data: Data) -> Data:
    """The best steal you haven't sniped yet, as the dashboard's Top pick chooses it.

    Most deal stars first, then cards that slipped through the cracks, then the
    brag tier, then the most dollars saved. A
    one-star pick (about the going rate) and an auction already bid past its
    max are never the top pick, and nor is a dear Buy It Now priced from a guess
    ("unverified"); a pick with no rating, from an older bot, can be.
    """
    good = [p for p in data["picks"] if p.get("tier") in TIER_RANK and not p.get("unverified")]
    steals = sorted(
        (p for p in good if (p.get("deal") or 0) >= 2 and not (
            p.get("is_auction") and p.get("max") is not None
            and (p.get("bid_now") or p.get("price") or 0) > p["max"])),
        key=lambda p: (-p["deal"], p.get("edge") not in EDGES, TIER_RANK[p["tier"]],
                       -_saved(p)))
    ranked = steals + [p for p in good if p.get("deal") is None]
    return next((p for p in ranked if p.get("snipe") is None), ranked[0] if ranked else {})


def _next_snipe(data: Data) -> datetime | None:
    ends = [_when(s["end_time"]) for s in _gixen(data).get("snipes", [])
            if not s.get("outbid")]
    now = dt_util.utcnow()
    return min((e for e in ends if e and e > now), default=None)


def _budget_left(data: Data) -> float | None:
    budget = data["settings"].get("monthly_budget") or 0
    return round(budget - data["collection"]["month_spent"], 2) if budget else None


def _market(data: Data) -> Data:
    """The sold-price scorecard; empty with a bot too old to keep one."""
    return data.get("market") or {}


def _lifetime(d: dict) -> dict:
    """The bot's lifetime numbers; empty from a bot too old to keep them."""
    return d.get("lifetime") or {}


def _under_max(data: Data) -> int | None:
    market = _market(data)
    return round(100 * market["under_max"] / market["calls"]) if market.get("calls") else None


def _pick(*keys: str) -> Callable[[Data], Data]:
    return lambda d: {k: d.get(k) for k in keys}


SENSORS: tuple[SnipeHuntSensor, ...] = (
    SnipeHuntSensor(
        key="status", device_class=SensorDeviceClass.ENUM,
        options=["ok", "stale", "failing"],
        value=lambda d: d["status"]["state"],
        attrs=lambda d: _pick("failing", "last_ok_job", "last_report")(d["status"]),
    ),
    SnipeHuntSensor(
        key="live_picks", state_class=MEASUREMENT,
        value=lambda d: d["status"]["live_picks"],
        attrs=lambda d: _pick("fire", "green", "yellow", "sales_based", "skipped")(d["status"]),
    ),
    SnipeHuntSensor(key="auction_picks", state_class=MEASUREMENT,
                      value=lambda d: d["status"]["auctions"]),
    SnipeHuntSensor(key="buy_now_picks", state_class=MEASUREMENT,
                      value=lambda d: d["status"]["buy_now"]),
    SnipeHuntSensor(
        key="need_snipe", state_class=MEASUREMENT,
        value=lambda d: len(d["status"]["need_snipe"]),
        attrs=lambda d: {"item_ids": d["status"]["need_snipe"],
                         "within_hours": d["settings"].get("need_snipe_hours")},
    ),
    SnipeHuntSensor(
        key="top_pick",
        value=lambda d: (_top_pick(d).get("card") or "")[:255] or None,
        attrs=lambda d: _pick("item_id", "tier", "price", "shipping", "total", "max",
                              "max_basis", "value", "deal", "deal_pct", "edge", "end_time", "seller", "url",
                              "snipe")(_top_pick(d)),
    ),
    SnipeHuntSensor(key="listings", state_class=MEASUREMENT,
                      value=lambda d: d["status"]["listings"]),
    SnipeHuntSensor(key="new_listings", state_class=MEASUREMENT, entity_category=DIAGNOSTIC,
                      value=lambda d: d["status"]["new_24h"]),
    SnipeHuntSensor(key="alerts_sent", state_class=MEASUREMENT, entity_category=DIAGNOSTIC,
                      value=lambda d: d["status"]["alerts_24h"],
                      attrs=lambda d: {"held_overnight": d["status"]["held_overnight"]}),
    SnipeHuntSensor(key="claude_cost_today", device_class=SensorDeviceClass.MONETARY,
                    native_unit_of_measurement="USD", suggested_display_precision=2,
                    entity_category=DIAGNOSTIC,
                    value=lambda d: d["status"].get("cost_today"),
                    attrs=lambda d: {"calls": d["status"].get("calls_today")}),
    SnipeHuntSensor(key="claude_cost_month", device_class=SensorDeviceClass.MONETARY,
                    native_unit_of_measurement="USD", suggested_display_precision=2,
                    entity_category=DIAGNOSTIC,
                    value=lambda d: d["status"].get("cost_month")),
    SnipeHuntSensor(key="last_search", device_class=SensorDeviceClass.TIMESTAMP,
                      entity_category=DIAGNOSTIC,
                      value=lambda d: _when(d["status"]["last_search"])),
    SnipeHuntSensor(key="last_good_run", device_class=SensorDeviceClass.TIMESTAMP,
                      entity_category=DIAGNOSTIC,
                      value=lambda d: _when(d["status"]["last_ok"]),
                      attrs=lambda d: {"job": d["status"]["last_ok_job"]}),
    SnipeHuntSensor(
        key="last_action", entity_category=DIAGNOSTIC,
        value=lambda d: ((d.get("last_action") or {}).get("message") or "")[:255] or None,
        attrs=lambda d: _pick("ok", "action", "at")(d.get("last_action") or {}),
    ),
    SnipeHuntSensor(
        key="gixen_snipes", state_class=MEASUREMENT,
        value=lambda d: len(_gixen(d)["snipes"]) if _gixen(d) else None,
        attrs=lambda d: _pick("problem", "read_at")(d.get("gixen") or {}),
    ),
    SnipeHuntSensor(key="gixen_over_max", state_class=MEASUREMENT,
                      value=lambda d: _gixen(d).get("outbid_count")),
    SnipeHuntSensor(key="gixen_committed", device_class=SensorDeviceClass.MONETARY,
                      native_unit_of_measurement="USD", suggested_display_precision=2,
                      value=lambda d: _gixen(d).get("committed")),
    SnipeHuntSensor(key="next_snipe", device_class=SensorDeviceClass.TIMESTAMP,
                      value=_next_snipe),
    SnipeHuntSensor(
        key="win_rate", native_unit_of_measurement=PERCENTAGE, state_class=MEASUREMENT,
        value=lambda d: d["record"]["rate"],
        attrs=lambda d: _pick("days", "wins", "losses", "gixen_wins", "gixen_losses",
                              "wins_week", "losses_week")(d["record"]),
    ),
    SnipeHuntSensor(
        key="sold_prices", state_class=MEASUREMENT,
        value=lambda d: _market(d).get("count"),
        attrs=lambda d: {"last_7_days": _market(d).get("count_7d")},
    ),
    SnipeHuntSensor(
        # every listing the bot has ever looked at, once each (needs a bot with lifetime.py)
        key="cards_scanned", state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement="listings",
        value=lambda d: _lifetime(d).get("totals", {}).get("listings"),
        attrs=lambda d: {"since": _lifetime(d).get("since"), "days": _lifetime(d).get("days"),
                         **_pick("auctions", "buy_it_now", "sellers", "picks", "fire", "alerts",
                                 "sold_prices", "snipes", "won", "lost", "bought", "spent",
                                 "ebay_calls", "runs")(_lifetime(d).get("totals", {})),
                         "next_milestone": (_lifetime(d).get("next_milestone") or {}).get("at")},
    ),
    SnipeHuntSensor(
        key="calls_under_max", native_unit_of_measurement=PERCENTAGE, state_class=MEASUREMENT,
        value=_under_max,
        attrs=lambda d: _pick("calls", "under_max", "over_max", "value_gap_pct",
                              "value_bias_pct")(_market(d)),
    ),
    SnipeHuntSensor(
        key="collection", state_class=MEASUREMENT,
        value=lambda d: d["collection"]["cards"],
        attrs=lambda d: _pick("rookies", "autos", "relics", "numbered", "graded",
                              "front_page", "dupes", "avg_paid", "by_status",
                              "by_year")(d["collection"]),
    ),
    SnipeHuntSensor(key="collection_spent", device_class=SensorDeviceClass.MONETARY,
                      state_class=SensorStateClass.TOTAL,
                      native_unit_of_measurement="USD", suggested_display_precision=2,
                      value=lambda d: d["collection"]["spent"]),
    SnipeHuntSensor(
        key="month_spend", device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement="USD", suggested_display_precision=2,
        value=lambda d: d["collection"]["month_spent"],
        attrs=lambda d: {"month": d["collection"]["month"],
                         "cards": d["collection"]["month_cards"]},
    ),
    SnipeHuntSensor(key="budget_left", device_class=SensorDeviceClass.MONETARY,
                      native_unit_of_measurement="USD", suggested_display_precision=2,
                      value=_budget_left),
    SnipeHuntSensor(
        key="to_pay", device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="USD", suggested_display_precision=2,
        value=lambda d: d["pipeline"]["unpaid_total"],
        attrs=lambda d: {"cards": d["pipeline"]["unpaid_cards"],
                         "sellers": [g["seller"] for g in d["pipeline"]["unpaid"]]},
    ),
    SnipeHuntSensor(key="in_transit", state_class=MEASUREMENT,
                      value=lambda d: d["pipeline"]["in_transit"]),
    SnipeHuntSensor(key="to_file", state_class=MEASUREMENT,
                      value=lambda d: d["pipeline"]["to_file"]),
    SnipeHuntSensor(key="want_list", value=lambda d: len(d["wantlist"])),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: SnipeHuntConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities(SnipeHuntSensorEntity(entry.runtime_data, d) for d in SENSORS)


class SnipeHuntSensorEntity(SnipeHuntEntity, SensorEntity):
    """One number or fact from the bot's snapshot."""

    entity_description: SnipeHuntSensor

    def __init__(self, coordinator, description: SnipeHuntSensor) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self.entity_description.value(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs is None:
            return None
        return self.entity_description.attrs(self.coordinator.data)

    @property
    def entity_picture(self) -> str | None:
        if self.entity_description.key == "top_pick":
            return _top_pick(self.coordinator.data).get("image")
        return None
