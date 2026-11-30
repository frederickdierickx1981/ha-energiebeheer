"""Read-only live check of the devices: python tools/live_read.py <sma_host> <aps_host> <amtron_host>"""

import asyncio
import sys
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.energiebeheer.devices.amtron import AmtronCharger  # noqa: E402
from custom_components.energiebeheer.devices.apsystems import ApsystemsEz1  # noqa: E402
from custom_components.energiebeheer.devices.sma import SmaInverter  # noqa: E402
from custom_components.energiebeheer.modbus import ModbusTcpClient  # noqa: E402


async def main(sma_host: str, aps_host: str, amtron_host: str) -> None:
    sma = SmaInverter(ModbusTcpClient(sma_host, 502, 3))
    amtron = AmtronCharger(ModbusTcpClient(amtron_host, 502, 1))
    async with aiohttp.ClientSession() as session:
        aps = ApsystemsEz1(session, aps_host)
        for name, device in (("SMA", sma), ("APsystems", aps), ("AMTRON", amtron)):
            try:
                print(name, await device.read())
            except Exception as err:  # noqa: BLE001
                print(name, "FOUT:", repr(err))
    await sma.client.close()
    await amtron.client.close()


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:4]))
