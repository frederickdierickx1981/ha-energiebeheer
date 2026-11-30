"""PV forecast (F10): clear-sky irradiance on the panel plane, reduced by KMI cloudiness, calibrated (WE-03)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import math

# KMI only gives a weather type; mapped to a fixed cloud fraction (F10).
CLOUD_COVER: dict[str, float] = {
    "sunny": 0.0,
    "clear-night": 0.0,
    "windy": 0.3,
    "partlycloudy": 0.45,
    "windy-variant": 0.6,
    "cloudy": 0.9,
    "lightning": 0.9,
    "rainy": 0.95,
    "snowy-rainy": 1.0,
    "snowy": 1.0,
    "pouring": 1.0,
    "lightning-rainy": 1.0,
    "hail": 1.0,
    "fog": 1.0,
    "exceptional": 1.0,
}
DEFAULT_CLOUD = 0.7
QUARTER = timedelta(minutes=15)


@dataclass(frozen=True)
class PvArray:
    name: str
    peak_w: float
    tilt_deg: float = 35.0
    azimuth_deg: float = 180.0  # 180 = south


def sun_position(t: datetime, lat: float, lon: float) -> tuple[float, float]:
    """Solar elevation and azimuth (degrees, azimuth from north clockwise), NOAA approximation."""
    t = t.astimezone(timezone.utc)
    doy = t.timetuple().tm_yday
    hour = t.hour + t.minute / 60 + t.second / 3600
    g = 2 * math.pi / 365 * (doy - 1 + (hour - 12) / 24)
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(g)
        - 0.032077 * math.sin(g)
        - 0.014615 * math.cos(2 * g)
        - 0.040849 * math.sin(2 * g)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(g)
        + 0.070257 * math.sin(g)
        - 0.006758 * math.cos(2 * g)
        + 0.000907 * math.sin(2 * g)
        - 0.002697 * math.cos(3 * g)
        + 0.00148 * math.sin(3 * g)
    )
    true_solar_min = hour * 60 + eqtime + 4 * lon
    ha = math.radians(true_solar_min / 4 - 180)
    phi = math.radians(lat)
    cos_zen = math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.cos(ha)
    zen = math.acos(max(-1.0, min(1.0, cos_zen)))
    sin_zen = math.sin(zen)
    if sin_zen < 1e-9:
        return 90 - math.degrees(zen), 180.0
    cos_az = (math.sin(decl) - math.sin(phi) * cos_zen) / (math.cos(phi) * sin_zen)
    az = math.degrees(math.acos(max(-1.0, min(1.0, cos_az))))
    if ha > 0:
        az = 360 - az
    return 90 - math.degrees(zen), az


def clear_sky_poa(t: datetime, lat: float, lon: float, tilt_deg: float, azimuth_deg: float) -> float:
    """Clear-sky irradiance on the panel plane in W/m² (Meinel beam, isotropic diffuse, albedo 0.2)."""
    elev, az = sun_position(t, lat, lon)
    if elev <= 0:
        return 0.0
    zen = 90 - elev
    cos_zen = math.cos(math.radians(zen))
    air_mass = 1 / (cos_zen + 0.50572 * (96.07995 - zen) ** -1.6364)  # Kasten-Young
    dni = 1353 * 0.7 ** (air_mass**0.678)
    dhi = 0.1 * dni
    ghi = dni * cos_zen + dhi
    tilt = math.radians(tilt_deg)
    cos_aoi = cos_zen * math.cos(tilt) + math.sin(math.radians(zen)) * math.sin(tilt) * math.cos(
        math.radians(az - azimuth_deg)
    )
    return (
        dni * max(cos_aoi, 0.0)
        + dhi * (1 + math.cos(tilt)) / 2
        + 0.2 * ghi * (1 - math.cos(tilt)) / 2
    )


def cloud_at(forecast: list[tuple[datetime, str]], t: datetime) -> float | None:
    """Cloud fraction of the hourly forecast entry that covers t."""
    current: str | None = None
    for start, condition in forecast:
        if start > t:
            break
        current = condition
    if current is None:
        return None
    return CLOUD_COVER.get(current, DEFAULT_CLOUD)


def pv_power(array: PvArray, t: datetime, lat: float, lon: float, cloud: float, k: float = 1.0) -> float:
    """F10 for one inverter, in W."""
    poa = clear_sky_poa(t, lat, lon, array.tilt_deg, array.azimuth_deg)
    return k * array.peak_w * poa / 1000 * (1 - 0.75 * cloud**3.4)


def forecast_quarters(
    arrays: list[PvArray],
    forecast: list[tuple[datetime, str]],
    start: datetime,
    lat: float,
    lon: float,
    k: float = 1.0,
) -> list[tuple[datetime, dict[str, float]]]:
    """Per quarter from `start` (aligned) to the end of the forecast: W per array."""
    if not forecast:
        return []
    t = start - timedelta(minutes=start.minute % 15, seconds=start.second, microseconds=start.microsecond)
    end = forecast[-1][0] + timedelta(hours=1)
    out: list[tuple[datetime, dict[str, float]]] = []
    while t < end:
        cloud = cloud_at(forecast, t + QUARTER / 2)
        if cloud is not None:
            out.append((t, {a.name: pv_power(a, t + QUARTER / 2, lat, lon, cloud, k) for a in arrays}))
        t += QUARTER
    return out


@dataclass
class Calibration:
    """k = Σ actual / Σ forecast over the last completed days (F10, WE-03)."""

    days: int = 14
    history: dict[str, list[float]] = field(default_factory=dict)  # iso date -> [actual Wh, forecast Wh]

    def update(self, day: date, hours: float, actual_w: float, forecast_w: float) -> None:
        row = self.history.setdefault(day.isoformat(), [0.0, 0.0])
        row[0] += actual_w * hours
        row[1] += forecast_w * hours
        for key in sorted(self.history)[: -(self.days + 1)]:
            del self.history[key]

    def factor(self, today: date) -> float:
        done = [v for k, v in self.history.items() if k < today.isoformat()][-self.days :]
        actual = sum(v[0] for v in done)
        forecast = sum(v[1] for v in done)
        if forecast < 1000:  # less than 1 kWh forecast in total: nothing to learn from
            return 1.0
        return max(0.3, min(1.5, actual / forecast))

    def restore(self, data: dict[str, list[float]]) -> None:
        self.history = {k: [float(v[0]), float(v[1])] for k, v in data.items()}
