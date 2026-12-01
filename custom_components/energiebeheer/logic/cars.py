"""Car presets: average real-world consumption in kWh/100 km as the car shows it (charging losses excluded)."""

from __future__ import annotations

# Macan: EV Database real-world average (ev-database.org, 12/2026); Mini Cooper SE F56: 28.9 kWh usable / 180 km EPA.
CARS: dict[str, tuple[str, float]] = {
    "macan": ("Porsche Macan Electric", 19.2),
    "mini_se": ("Mini Cooper SE (2020–2024)", 16.1),
}
CAR_OPTIONS = list(CARS)
DEFAULT_CAR = "macan"
