"""Psychrometrics: relative humidity and temperature to absolute humidity (stdlib only)."""

import math


def absolute_humidity(rh: float, temp_c: float) -> float:
    """Return absolute humidity in g/m³ for `rh` in % and `temp_c` in °C (Magnus formula)."""
    vapour_hpa = 6.112 * math.exp(17.67 * temp_c / (temp_c + 243.5)) * rh / 100
    return 216.74 * vapour_hpa / (temp_c + 273.15)
