from dataclasses import dataclass
from decimal import Decimal

import pytest

from umbrella.services.pricing import (
    UnitConversionError,
    calculate_landed_cost,
    convert_unit,
)


@dataclass
class Retailer:
    shipping_threshold: Decimal | None
    flat_shipping: Decimal
    membership_active: bool
    estimated_tax_rate: Decimal


def test_mass_conversion():
    assert convert_unit(1, "lb", "oz") == Decimal("16.000000")
    assert convert_unit(1, "oz", "g") == Decimal("28.349500")
    assert convert_unit(1, "kg", "g") == Decimal("1000.000000")


def test_volume_conversion():
    assert convert_unit(1, "gal", "fl_oz") == Decimal("128.000000")
    assert convert_unit(1, "qt", "fl_oz") == Decimal("32.000000")
    assert convert_unit(1, "l", "ml") == Decimal("1000.000000")


def test_discrete_same_unit_conversion():
    assert convert_unit(84, "count", "count") == Decimal("84")
    assert convert_unit(12, "sheet", "sheet") == Decimal("12")


@pytest.mark.parametrize(
    ("source", "target"), [("oz", "count"), ("fl_oz", "g"), ("count", "sheet")]
)
def test_incompatible_units_raise(source, target):
    with pytest.raises(UnitConversionError):
        convert_unit(1, source, target)


def test_landed_cost_with_shipping_and_tax():
    retailer = Retailer(
        shipping_threshold=Decimal("35"),
        flat_shipping=Decimal("5"),
        membership_active=False,
        estimated_tax_rate=Decimal("0.055"),
    )
    cost = calculate_landed_cost(Decimal("19.99"), Decimal("84"), retailer)
    assert cost.shipping_cost == Decimal("5.0000")
    assert cost.tax_cost == Decimal("1.3745")
    assert cost.landed_price == Decimal("26.3645")
    assert cost.effective_unit_price == Decimal("0.3139")


def test_landed_cost_free_shipping_threshold():
    retailer = Retailer(
        shipping_threshold=Decimal("35"),
        flat_shipping=Decimal("5"),
        membership_active=False,
        estimated_tax_rate=Decimal("0"),
    )
    cost = calculate_landed_cost(Decimal("35"), Decimal("10"), retailer)
    assert cost.shipping_cost == Decimal("0.0000")
    assert cost.landed_price == Decimal("35.0000")
    assert cost.effective_unit_price == Decimal("3.5000")


def test_landed_cost_membership_free_shipping():
    retailer = Retailer(
        shipping_threshold=Decimal("0"),
        flat_shipping=Decimal("5"),
        membership_active=True,
        estimated_tax_rate=Decimal("0.1"),
    )
    cost = calculate_landed_cost(Decimal("10"), Decimal("2"), retailer)
    assert cost.shipping_cost == Decimal("0.0000")
    assert cost.tax_cost == Decimal("1.0000")
    assert cost.landed_price == Decimal("11.0000")
