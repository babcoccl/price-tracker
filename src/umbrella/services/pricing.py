from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Protocol


class UnitConversionError(ValueError):
    pass


class RetailerEconomics(Protocol):
    shipping_threshold: Decimal | None
    flat_shipping: Decimal
    membership_active: bool
    estimated_tax_rate: Decimal


@dataclass(frozen=True)
class LandedCost:
    shipping_cost: Decimal
    tax_cost: Decimal
    landed_price: Decimal
    effective_unit_price: Decimal


MASS_TO_GRAMS = {
    "g": Decimal("1"),
    "oz": Decimal("28.3495"),
    "lb": Decimal("453.592"),
    "kg": Decimal("1000"),
}
VOLUME_TO_ML = {
    "ml": Decimal("1"),
    "fl_oz": Decimal("29.5735"),
    "qt": Decimal("946.352"),
    "gal": Decimal("3785.4080"),
    "l": Decimal("1000"),
}
DISCRETE_UNITS = {"count", "sheet"}
QUANTITY_PLACES = Decimal("0.000001")
MONEY_PLACES = Decimal("0.0001")


def decimal_value(value: Decimal | int | str) -> Decimal:
    try:
        return value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise UnitConversionError(f"Invalid numeric quantity: {value!r}") from exc


def normalize_unit(unit: str) -> str:
    return unit.strip().lower()


def convert_unit(quantity: Decimal | int | str, from_unit: str, to_unit: str) -> Decimal:
    source = normalize_unit(from_unit)
    target = normalize_unit(to_unit)
    qty = decimal_value(quantity)

    if source == target:
        return qty

    source_dimension = dimension_for_unit(source)
    target_dimension = dimension_for_unit(target)
    if source_dimension != target_dimension or source_dimension == "discrete":
        raise UnitConversionError(
            f"Cannot convert {from_unit} to {to_unit}: incompatible dimensions"
        )

    factors = MASS_TO_GRAMS if source_dimension == "mass" else VOLUME_TO_ML
    converted = qty * factors[source] / factors[target]
    return converted.quantize(QUANTITY_PLACES, rounding=ROUND_HALF_UP)


def dimension_for_unit(unit: str) -> str:
    if unit in MASS_TO_GRAMS:
        return "mass"
    if unit in VOLUME_TO_ML:
        return "volume"
    if unit in DISCRETE_UNITS:
        return "discrete"
    raise UnitConversionError(f"Unsupported unit: {unit}")


def q4(value: Decimal) -> Decimal:
    return value.quantize(MONEY_PLACES, rounding=ROUND_HALF_UP)


def calculate_landed_cost(
    raw_price: Decimal | int | str,
    base_unit_qty: Decimal | int | str,
    retailer: RetailerEconomics,
) -> LandedCost:
    price = decimal_value(raw_price)
    quantity = decimal_value(base_unit_qty)
    if quantity <= 0:
        raise ValueError("base_unit_qty must be greater than zero")

    threshold = retailer.shipping_threshold
    free_shipping = retailer.membership_active or (
        threshold is not None and threshold != 0 and price >= threshold
    )
    shipping = Decimal("0") if free_shipping else decimal_value(retailer.flat_shipping)
    tax = (price + shipping) * decimal_value(retailer.estimated_tax_rate)
    landed = price + shipping + tax

    return LandedCost(
        shipping_cost=q4(shipping),
        tax_cost=q4(tax),
        landed_price=q4(landed),
        effective_unit_price=q4(landed / quantity),
    )
