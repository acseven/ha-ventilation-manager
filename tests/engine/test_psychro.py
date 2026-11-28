import pytest

from custom_components.ventilation_manager.engine.psychro import absolute_humidity


def test_humid_looking_outside_air_is_drier_in_absolute_terms() -> None:
    # 89 % RH at 14 °C looked wet, but it holds less water than typical inside air.
    outside = absolute_humidity(89, 14)
    assert outside == pytest.approx(10.7, abs=0.1)
    assert outside < 12.6


def test_known_points() -> None:
    assert absolute_humidity(100, 20) == pytest.approx(17.3, abs=0.1)
    assert absolute_humidity(0, 20) == 0
