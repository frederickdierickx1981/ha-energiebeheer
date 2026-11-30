"""Frank Energie GraphQL client: customer prices (login) with public BE prices as fallback (TR-01)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import aiohttp

from .logic.prices import PriceSlot

URL = "https://graphql.frankenergie.nl/"
TIMEOUT = aiohttp.ClientTimeout(total=20)

_LOGIN = (
    "mutation Login($email: String!, $password: String!) "
    "{ login(email: $email, password: $password) { authToken refreshToken } }"
)
_RENEW = (
    "mutation RenewToken($authToken: String!, $refreshToken: String!) "
    "{ renewToken(authToken: $authToken, refreshToken: $refreshToken) { authToken refreshToken } }"
)
_SITES = "query { userSites { reference segments status } }"
_CUSTOMER_PRICES = (
    "query($date: String!, $site: String!) { customerMarketPrices(date: $date, siteReference: $site) "
    "{ electricityPrices { from till marketPrice marketPricePlus } } }"
)
_PUBLIC_PRICES = (
    "query($date: String!) { marketPrices(date: $date) "
    "{ electricityPrices { from till marketPrice marketPricePlus } } }"
)


class FrankError(Exception):
    """Network or API error."""


class FrankAuthError(FrankError):
    """Login or token refresh refused."""


class FrankNoPrices(FrankError):
    """The day's prices are not published yet."""


@dataclass
class FrankTokens:
    auth: str
    refresh: str


def parse_prices(rows: list[dict[str, Any]]) -> list[PriceSlot]:
    slots = []
    for row in rows or []:
        if row.get("marketPrice") is None or row.get("marketPricePlus") is None:
            continue
        slots.append(
            PriceSlot(
                start=datetime.fromisoformat(row["from"].replace("Z", "+00:00")),
                end=datetime.fromisoformat(row["till"].replace("Z", "+00:00")),
                market=float(row["marketPrice"]),
                market_plus=float(row["marketPricePlus"]),
            )
        )
    return sorted(slots, key=lambda s: s.start)


class FrankClient:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session

    async def _gql(
        self,
        query: str,
        variables: dict[str, Any],
        token: str | None = None,
        country: str | None = None,
    ) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if country:
            headers["x-country"] = country
        try:
            async with self._session.post(
                URL, json={"query": query, "variables": variables}, headers=headers, timeout=TIMEOUT
            ) as resp:
                resp.raise_for_status()
                body = await resp.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise FrankError(str(err)) from err
        if errors := body.get("errors"):
            message = str(errors[0].get("message", errors[0]))
            if any(k in message.lower() for k in ("auth", "token", "login", "credentials", "password")):
                raise FrankAuthError(message)
            if "no marketprices found" in message.lower():
                raise FrankNoPrices(message)
            raise FrankError(message)
        return body.get("data") or {}

    async def login(self, email: str, password: str) -> FrankTokens:
        data = await self._gql(_LOGIN, {"email": email, "password": password})
        result = data.get("login") or {}
        if not result.get("authToken"):
            raise FrankAuthError("login refused")
        return FrankTokens(result["authToken"], result.get("refreshToken") or "")

    async def renew(self, tokens: FrankTokens) -> FrankTokens:
        data = await self._gql(_RENEW, {"authToken": tokens.auth, "refreshToken": tokens.refresh})
        result = data.get("renewToken") or {}
        if not result.get("authToken"):
            raise FrankAuthError("token renewal refused")
        return FrankTokens(result["authToken"], result.get("refreshToken") or tokens.refresh)

    async def site_reference(self, token: str) -> str:
        sites = (await self._gql(_SITES, {}, token)).get("userSites") or []
        if not sites:
            raise FrankError("no delivery site on this account")
        active = [s for s in sites if str(s.get("status", "")).upper() in ("IN_DELIVERY", "ACTIVE")]
        return (active or sites)[0]["reference"]

    async def customer_prices(self, token: str, site: str, day: date) -> list[PriceSlot]:
        try:
            data = await self._gql(_CUSTOMER_PRICES, {"date": day.isoformat(), "site": site}, token)
        except FrankNoPrices:
            return []
        return parse_prices((data.get("customerMarketPrices") or {}).get("electricityPrices"))

    async def public_prices(self, day: date) -> list[PriceSlot]:
        try:
            data = await self._gql(_PUBLIC_PRICES, {"date": day.isoformat()}, country="BE")
        except FrankNoPrices:
            return []
        return parse_prices((data.get("marketPrices") or {}).get("electricityPrices"))
