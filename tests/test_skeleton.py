import importlib


def test_engine_package_imports() -> None:
    engine = importlib.import_module("custom_components.ventilation_manager.engine")
    assert engine.__doc__
