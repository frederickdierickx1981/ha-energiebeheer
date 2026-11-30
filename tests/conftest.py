import sys
from pathlib import Path

# Import the pure modules (logic/, modbus.py) without loading Home Assistant.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "energiebeheer"))
