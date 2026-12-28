"""Unit conversion from an explicit table, with exact arithmetic.

Symbols are case-sensitive (``mM`` is not ``MM``). Only units of the same
dimension are converted. Mass to molar concentration needs a molar mass and is
refused. A unit that is not in the table can still be used when the source and
the field print it the same way.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction
from typing import Any, Dict, Optional, Tuple

from refchecker.curation.textmatch import fold

UNITS_VERSION = 1

Dimension = Tuple[Tuple[str, int], ...]


class UnitProblem(ValueError):
    """The value cannot be converted. ``code`` is a verifier reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _build() -> Dict[str, Tuple[Dict[str, int], Fraction]]:
    table: Dict[str, Tuple[Dict[str, int], Fraction]] = {}

    def add(names: str, dimension: Dict[str, int], factor: Any) -> None:
        for name in names.split():
            table[name] = (dimension, Fraction(factor))

    mass, length, volume, seconds = {'mass': 1}, {'length': 1}, {'length': 3}, {'time': 1}
    amount, molar, pressure, energy = {'amount': 1}, {'amount': 1, 'length': -3}, {'pressure': 1}, {'energy': 1}
    for names, factor in (('kg', 1000), ('g', 1), ('mg', '1/1000'), ('μg ug mcg', '1/1000000'), ('ng', '1/1000000000'),
                          ('pg', '1/1000000000000')):
        add(names, mass, factor)
    for names, factor in (('km', 1000), ('m', 1), ('cm', '1/100'), ('mm', '1/1000'), ('μm um', '1/1000000'),
                          ('nm', '1/1000000000')):
        add(names, length, factor)
    for names, factor in (('L l litre litres liter liters', '1/1000'), ('dL dl', '1/10000'), ('mL ml', '1/1000000'),
                          ('μL μl uL ul', '1/1000000000'), ('nL nl', '1/1000000000000')):
        add(names, volume, factor)
    for names, factor in (('s sec second seconds', 1), ('ms', '1/1000'), ('min mins minute minutes', 60),
                          ('h hr hrs hour hours', 3600), ('d day days', 86400), ('wk week weeks', 604800)):
        add(names, seconds, factor)
    add('mo month months', {'month': 1}, 1)
    add('y yr yrs year years', {'month': 1}, 12)
    for names, factor in (('mol', 1), ('mmol', '1/1000'), ('μmol umol', '1/1000000'), ('nmol', '1/1000000000'),
                          ('pmol', '1/1000000000000')):
        add(names, amount, factor)
    for names, factor in (('M', 1000), ('mM', 1), ('μM uM', '1/1000'), ('nM', '1/1000000'), ('pM', '1/1000000000')):
        add(names, molar, factor)
    for names, factor in (('Pa', 1), ('hPa', 100), ('kPa', 1000), ('MPa', 1000000), ('bar', 100000), ('mbar', 100),
                          ('mmHg', '133.322387415'), ('atm', 101325)):
        add(names, pressure, factor)
    for names, factor in (('J', 1), ('kJ', 1000), ('cal', '4.184'), ('kcal', 4184)):
        add(names, energy, factor)
    add('IU', {'international unit': 1}, 1)
    add('U', {'enzyme unit': 1}, 1)
    add('%', {}, '1/100')
    add('‰', {}, '1/1000')
    add('1 fraction proportion', {}, 1)
    return table


_TABLE = _build()
#: K = (value + offset) * factor
_TEMPERATURES = {'K': (Fraction(1), Fraction(0)), '°C': (Fraction(1), Fraction('273.15')),
                 '°F': (Fraction(5, 9), Fraction('459.67'))}
_TEMPERATURE_ALIASES = {'℃': '°C', '℉': '°F', 'ºC': '°C', 'ºF': '°F', '° C': '°C', '° F': '°F', 'degC': '°C', 'degF': '°F'}
_SUPERSCRIPT_DIGITS = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻', '0123456789+-')


@dataclass
class Unit:
    text: str
    dimension: Dimension
    factor: Fraction
    temperature: str = ''


def clean(unit: str) -> str:
    text = fold(unit or '').text.strip().strip('()[]').strip()
    return _TEMPERATURE_ALIASES.get(text, text)


def parse_unit(unit: str) -> Optional[Unit]:
    """A unit made of known symbols (``mg/kg``, ``mg kg⁻¹``, ``g per L``), or None."""
    text = clean(unit)
    if not text:
        return None
    if text in _TEMPERATURES:
        return Unit(text, (('temperature', 1),), Fraction(1), text)
    parts = re.split(r'\s*(/|\bper\b)\s*', text)
    dimension: Dict[str, int] = {}
    factor = Fraction(1)
    sign = 1
    for index, part in enumerate(parts):
        if index % 2:
            sign = -1
            continue
        for symbol in re.split(r'[\s\u00b7*]+', part.strip('() ')):
            match = re.fullmatch(r'(.*?[^\d⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻+^-]|1)(?:\^?([+-]?\d)|([⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]))?', symbol)
            if not match or match.group(1) not in _TABLE:
                return None
            power = int(match.group(2) or (match.group(3) or '1').translate(_SUPERSCRIPT_DIGITS)) * sign
            base, scale = _TABLE[match.group(1)]
            for name, exponent in base.items():
                dimension[name] = dimension.get(name, 0) + exponent * power
            factor *= scale ** power
    return Unit(text, tuple(sorted((name, exponent) for name, exponent in dimension.items() if exponent)), factor)


def significant_digits(value: Decimal) -> int:
    return max(1, len(value.as_tuple().digits))


def _exact(value: Fraction) -> Optional[Decimal]:
    denominator = value.denominator
    for prime in (2, 5):
        while denominator % prime == 0:
            denominator //= prime
    if denominator != 1:
        return None
    return Context(prec=60).divide(Decimal(value.numerator), Decimal(value.denominator))


def _power_of_ten(value: Fraction) -> bool:
    big = max(value.numerator, value.denominator)
    return min(value.numerator, value.denominator) == 1 and str(big).rstrip('0') == '1'


def convert(value: Decimal, source: str, target: str) -> Tuple[Decimal, Dict[str, Any]]:
    """``(result, record)``. The record states the factor or formula, and any rounding.

    Powers of ten and whole-number factors are exact. Other results are rounded
    to the significant digits printed in the source (at least two), so the
    conversion does not add precision; the unrounded value is recorded.
    """
    given, wanted = clean(source), clean(target)
    record: Dict[str, Any] = {'from': given, 'to': wanted, 'units_version': UNITS_VERSION}
    if given == wanted:
        return value, {}
    left, right = parse_unit(source), parse_unit(target)
    if left is None or right is None:
        unknown = given if left is None else wanted
        raise UnitProblem('unknown_unit', f'"{unknown}" is not a unit this tool can convert')
    if left.dimension != right.dimension:
        pair = {left.dimension, right.dimension}
        if (('length', -3), ('mass', 1)) in pair and (('amount', 1), ('length', -3)) in pair:
            raise UnitProblem('unit_mismatch', f'"{given}" to "{wanted}" needs a molar mass')
        raise UnitProblem('unit_mismatch', f'"{given}" could not be converted to "{wanted}"')
    if left.temperature:
        scale, offset = _TEMPERATURES[left.temperature]
        kelvin = (Fraction(value) + offset) * scale
        scale, offset = _TEMPERATURES[right.temperature]
        exact = kelvin / scale - offset
        places = max(0, -int(value.as_tuple().exponent))
        rounded = _round_places(exact, places)
        record['formula'] = _temperature_formula(left.temperature, right.temperature)
    else:
        factor = left.factor / right.factor
        if factor == 1:
            return value, {}
        exact = Fraction(value) * factor
        record['factor'] = str(_exact(factor) if _exact(factor) is not None else factor)
        rounded = None
        if _power_of_ten(factor):
            shift = len(str(factor.numerator)) - len(str(factor.denominator))
            rounded = value.scaleb(shift)
        else:
            whole = _exact(exact)
            digits = significant_digits(value)
            if whole is not None and (factor.denominator == 1 or len(whole.normalize().as_tuple().digits) <= digits + 1):
                rounded = whole.normalize()
            else:
                digits = max(2, digits)
                rounded = Context(prec=digits, rounding=ROUND_HALF_EVEN).divide(
                    Decimal(exact.numerator), Decimal(exact.denominator))
    if Fraction(rounded) != exact:
        unrounded = _exact(exact)
        record['rounded'] = True
        record['unrounded'] = plain(unrounded) if unrounded is not None else plain(
            Context(prec=20).divide(Decimal(exact.numerator), Decimal(exact.denominator)))
    return rounded, record


def _round_places(value: Fraction, places: int) -> Decimal:
    scaled = value * 10 ** places
    whole = Context(prec=60, rounding=ROUND_HALF_EVEN).divide(Decimal(scaled.numerator), Decimal(scaled.denominator))
    return whole.quantize(Decimal(1), rounding=ROUND_HALF_EVEN).scaleb(-places)


def _temperature_formula(source: str, target: str) -> str:
    return {
        ('°C', 'K'): 'K = °C + 273.15', ('K', '°C'): '°C = K - 273.15',
        ('°F', '°C'): '°C = (°F - 32) × 5/9', ('°C', '°F'): '°F = °C × 9/5 + 32',
        ('°F', 'K'): 'K = (°F + 459.67) × 5/9', ('K', '°F'): '°F = K × 9/5 - 459.67',
    }[(source, target)]


def plain(value: Decimal) -> str:
    """Decimal text without an exponent, keeping trailing zeros (1.50 stays 1.50)."""
    return f'{value:f}'
