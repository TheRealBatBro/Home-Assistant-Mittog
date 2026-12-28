"""Train composition: length, where it stops on the platform, wheelchair and bike places.

Both tables and every rule here mirror the mittog.dk web app:

- units.json: rolling stock by litra (unit type) -> type, length in metres, and for
  S-tog the number of door sections drawn per unit (SA = 4, SE = 2).
- stog_platforms.json: S-tog station -> track -> 8 platform sections with stop
  markers per direction. A marker lists the train lengths (in sections) that stop
  with their front there; "S" is the full-length stop.

S-tog: every route of a train is one unit. The wheelchair place is the front door
section of the first unit; bikes go in every SA section except the third, and in one
SE section depending on direction. Regional trains list their doors and services in
the feed, so those are read as they are.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
import json
from pathlib import Path
from typing import Any

FULL_STOG_SECTIONS = 8
# Operators mittog.dk draws as a single unit with wheelchair and bike places.
SINGLE_UNIT_OPERATORS = frozenset(
    {
        "DSB Vores Tog",
        "Nordjyske Jernbaner",
        "Regionstog A/S",
        "Midtjyske Jernbaner",
        "GoCollective",
        "Lokaltog",
        "Øvrige",
    }
)
# Units where mittog.dk ignores the feed's wheelchair flag.
NO_WHEELCHAIR_UNITS = frozenset({"BK", "B"})


@cache
def _table(name: str) -> dict[str, Any]:
    return json.loads((Path(__file__).parent / name).read_text(encoding="utf-8"))


def load_tables() -> None:
    """Read the tables; call from an executor before first use on the event loop."""
    _table("units.json")
    _table("stog_platforms.json")


@dataclass(slots=True)
class Section:
    """One door section (S-tog) or one door (regional train), front first."""

    unit: str
    door: str | None = None
    wheelchair: bool = False
    bike: bool = False
    first_class: bool = False
    quiet: bool = False
    platform_section: int | None = None

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"unit": self.unit}
        if self.door:
            data["door"] = self.door
        if self.platform_section is not None:
            data["platform_section"] = self.platform_section
        for key in ("wheelchair", "bike", "first_class", "quiet"):
            if getattr(self, key):
                data[key] = True
        return data


@dataclass(slots=True)
class Composition:
    units: list[str] = field(default_factory=list)
    sections: list[Section] = field(default_factory=list)
    stog: bool = False
    length_m: float | None = None
    platform_sections: list[int] = field(default_factory=list)

    @property
    def length(self) -> int | None:
        """Length in door sections for S-tog (a full train is 8)."""
        return len(self.sections) if self.stog and self.sections else None

    def _where(self, attr: str) -> list[Any]:
        found = []
        for section in self.sections:
            if getattr(section, attr):
                found.append(section.platform_section if self.stog else section.door)
        return [f for f in found if f is not None]

    def summary(self) -> dict[str, Any]:
        """The compact part, for every departure in the list."""
        if not self.sections:
            return {}
        data: dict[str, Any] = {"units": self.units}
        if self.stog:
            data["length"] = self.length
            data["max_length"] = FULL_STOG_SECTIONS
            if self.platform_sections:
                data["platform_sections"] = self.platform_sections
        if self.length_m:
            data["length_m"] = round(self.length_m, 1)
        data["wheelchair"] = self._where("wheelchair")
        data["bike"] = self._where("bike")
        return data

    def as_dict(self) -> list[dict[str, Any]]:
        return [section.as_dict() for section in self.sections]


def _platform_position(
    station: str, track: str | None, arrival: str | None, departure: str | None, length: int
) -> list[int]:
    """Platform sections (1-8, as drawn on mittog.dk) an S-tog of this length stops at."""
    if not track or not arrival:
        return []
    markers = _table("stog_platforms.json").get(station, {}).get(track.split("-")[0])
    if not markers:
        return []
    for slot in markers:
        values = slot.get(arrival)
        if not values:
            continue
        first = values[0]
        if length in values or "S" in values or (isinstance(first, int) and first > length):
            total = len(markers)
            start = total - slot["id"] if arrival == departure else slot["id"] - length
            start = max(0, min(start, total - length))
            return list(range(start + 1, start + length + 1))
    return []


def stog_composition(
    routes: list[dict[str, Any]],
    station: str,
    track: str | None,
    arrival: str | None,
    departure: str | None,
) -> Composition:
    units = _table("units.json")
    comp = Composition(stog=True)
    for index, route in enumerate(routes):
        litra = str(route.get("UnitType") or "")
        doors = units.get(litra, {}).get("sections")
        if not doors:
            continue
        comp.units.append(litra)
        for n in range(doors):
            comp.sections.append(
                Section(
                    unit=litra,
                    wheelchair=index == 0 and n == 0,
                    bike=(litra == "SA" and n != 2)
                    or (litra == "SE" and ((departure == "DOWN" and n == 1) or (departure == "UP" and n == 0))),
                )
            )
    if comp.sections:
        comp.platform_sections = _platform_position(station, track, arrival, departure, len(comp.sections))
        if len(comp.platform_sections) == len(comp.sections):
            for section, slot in zip(comp.sections, comp.platform_sections, strict=True):
                section.platform_section = slot
    return comp


def regional_composition(operator: str, routes: list[dict[str, Any]]) -> Composition:
    units = _table("units.json")
    comp = Composition()
    length = 0.0
    for route in routes:
        if route.get("NotAccessibleToPassengers"):
            continue
        litra = str(route.get("UnitType") or "")
        if not litra:
            continue
        comp.units.append(litra)
        info = units.get(litra, {})
        if operator in SINGLE_UNIT_OPERATORS:
            comp.sections.append(Section(unit=litra, wheelchair=True, bike=True))
            length += 43
            continue
        length += float(info.get("length") or 0)
        for door in route.get("Doors") or []:
            services = set(door.get("Services") or [])
            comp.sections.append(
                Section(
                    unit=litra,
                    door=str(door.get("Number") or "") or None,
                    wheelchair="PlacesForHandicapped" in services and litra not in NO_WHEELCHAIR_UNITS,
                    bike="BicycleCoaches" in services,
                    first_class="FirstClass" in services,
                    quiet="QuietZone" in services,
                )
            )
    comp.length_m = length or None
    return comp
