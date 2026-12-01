"""Car presets: average real-world consumption in kWh/100 km as the car shows it (charging losses excluded)."""

from __future__ import annotations

CAR_OTHER = "andere"

# EV Database real-world averages (ev-database.org, 12/2026); Mini Cooper SE F56: 28.9 kWh usable / 180 km EPA.
CARS: dict[str, tuple[str, float]] = {
    "macan": ("Porsche Macan Electric", 19.2),
    "macan_4": ("Porsche Macan 4 / 4S Electric", 20.2),
    "macan_turbo": ("Porsche Macan GTS / Turbo Electric", 20.4),
    "mini_se": ("Mini Cooper SE (2020–2024)", 16.1),
}
CAR_OPTIONS = [*CARS, CAR_OTHER]
