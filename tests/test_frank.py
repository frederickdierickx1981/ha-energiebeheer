from datetime import date

import pytest

from custom_components.energiebeheer.frank import FrankClient, FrankError


class _Resp:
    def __init__(self, body):
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    async def json(self):
        return self._body


class _Session:
    def __init__(self, body):
        self.body = body

    def post(self, *args, **kwargs):
        return _Resp(self.body)


async def test_unpublished_day_is_empty_not_an_error():
    body = {"errors": [{"message": "No marketprices found for segment ELECTRICITY for 2026-12-02"}]}
    client = FrankClient(_Session(body))
    assert await client.public_prices(date(2026, 12, 2)) == []
    assert await client.customer_prices("token", "site", date(2026, 12, 2)) == []


async def test_other_errors_still_raise():
    client = FrankClient(_Session({"errors": [{"message": "Internal server error"}]}))
    with pytest.raises(FrankError):
        await client.public_prices(date(2026, 12, 2))
