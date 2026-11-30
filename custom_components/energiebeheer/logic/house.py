"""Expected house consumption per weekday and quarter (F11, OP-07), learned while running."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, tzinfo

DEFAULT_HOUSE_W = 500.0
ALPHA = 0.25  # one sample per quarter per week: ~ the last 4 weeks dominate


@dataclass
class HouseProfile:
    tz: tzinfo
    values: dict[str, float] = field(default_factory=dict)
    _key: str | None = None
    _sum: float = 0.0
    _n: int = 0

    def key(self, t: datetime) -> str:
        local = t.astimezone(self.tz)
        return f"{local.weekday()}-{(local.hour * 60 + local.minute) // 15}"

    def update(self, t: datetime, p_house: float | None) -> None:
        """Average the quarter's samples, then blend into the profile when the quarter changes."""
        key = self.key(t)
        if key != self._key:
            if self._key is not None and self._n:
                avg = self._sum / self._n
                old = self.values.get(self._key)
                self.values[self._key] = avg if old is None else old + ALPHA * (avg - old)
            self._key, self._sum, self._n = key, 0.0, 0
        if p_house is not None:
            self._sum += max(p_house, 0.0)
            self._n += 1

    def expected(self, t: datetime) -> float:
        if (value := self.values.get(self.key(t))) is not None:
            return value
        if self.values:
            return sum(self.values.values()) / len(self.values)
        return DEFAULT_HOUSE_W

    def restore(self, data: dict[str, float]) -> None:
        self.values = {k: float(v) for k, v in data.items()}
