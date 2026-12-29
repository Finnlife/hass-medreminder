"""Read the codes printed on medication boxes.

A box carries its number as an EAN, as a PZN or inside a DataMatrix that also
holds the lot, the expiry date and a serial number. What a user stored for a
medication may be any of these, so both sides are reduced to comparable keys.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

GROUP_SEPARATOR = "\x1d"
RECORD_SEPARATOR = "\x1e"
END_OF_TRANSMISSION = "\x04"
IFA_HEADER = f"[)>{RECORD_SEPARATOR}06"

SYMBOLOGY_PREFIX = re.compile(r"^\][A-Za-z]\d")

# GS1 application identifiers found on medication boxes. The value is the fixed
# length of the field, or None when it runs up to the next separator.
GS1_IDENTIFIERS: dict[str, int | None] = {
    "01": 14,  # GTIN or NTIN
    "11": 6,  # production date
    "17": 6,  # expiry date
    "10": None,  # lot
    "21": None,  # serial number
    "710": None,  # national number, Germany (PZN)
    "711": None,  # France
    "712": None,  # Spain
    "713": None,  # Brazil
    "714": None,  # Portugal
}


@dataclass(slots=True)
class ProductCode:
    """What a printed code says about the box it is on."""

    raw: str
    format: str = "plain"
    gtin: str | None = None
    pzn: str | None = None
    lot_number: str | None = None
    expires_on: str | None = None
    serial: str | None = None
    keys: set[str] = field(default_factory=set)


def parse_product_code(value: str) -> ProductCode:
    """Split an EAN, PZN, GS1 or IFA code into comparable parts."""
    text = str(value or "").strip()
    code = ProductCode(raw=text)
    # Some scanners put the symbology in front, such as "]d2" for a DataMatrix.
    data = SYMBOLOGY_PREFIX.sub("", text).lstrip(GROUP_SEPARATOR)
    numbers = [text, data]

    if data.startswith(IFA_HEADER):
        code.format = "ifa"
        numbers.extend(_parse_ifa(data, code))
    elif re.match(r"^01\d{14}", data):
        code.format = "gs1"
        _parse_gs1(data, code)
    elif re.fullmatch(r"\d{13,14}", data):
        code.gtin = data.zfill(14)
        code.pzn = _pzn_from_gtin(code.gtin)

    for number in (*numbers, code.gtin, code.pzn):
        code.keys |= _keys(number)
    return code


def _keys(value: str | None) -> set[str]:
    """Return a number the way it is compared, whatever way it was written."""
    key = re.sub(r"[\s\-]", "", value or "").upper().removeprefix("PZN")
    if not key:
        return set()
    # A PZN and a GTIN are often stored without their leading zeros.
    if key.isdigit() and key.strip("0"):
        return {key.lstrip("0")}
    return {key}


def _pzn_from_gtin(gtin: str) -> str | None:
    # German NTIN: 0 + 4150 + PZN (8 digits) + check digit.
    return gtin[5:13] if len(gtin) == 14 and gtin.startswith("04150") else None


def _pzn_from_ppn(ppn: str) -> str | None:
    # PPN: 11 + PZN (8 digits) + 2 check digits.
    return ppn[2:10] if len(ppn) == 12 and ppn.startswith("11") else None


def _parse_gs1(data: str, code: ProductCode) -> None:
    position = 0
    while position < len(data):
        if data[position] == GROUP_SEPARATOR:
            position += 1
            continue
        identifier = next(
            (key for key in GS1_IDENTIFIERS if data.startswith(key, position)), None
        )
        if identifier is None:
            return
        position += len(identifier)
        length = GS1_IDENTIFIERS[identifier]
        if length is None:
            end = data.find(GROUP_SEPARATOR, position)
            end = len(data) if end == -1 else end
        else:
            end = position + length
            if end > len(data):
                return
        value = data[position:end]
        position = end
        if identifier == "01":
            code.gtin = value
            code.pzn = code.pzn or _pzn_from_gtin(value)
        elif identifier == "17":
            code.expires_on = _expiry_date(value)
        elif identifier == "10":
            code.lot_number = value
        elif identifier == "21":
            code.serial = value
        elif identifier == "710":
            code.pzn = value


def _parse_ifa(data: str, code: ProductCode) -> list[str]:
    numbers: list[str] = []
    body = data[len(IFA_HEADER) :].split(RECORD_SEPARATOR, 1)[0]
    for part in body.rstrip(END_OF_TRANSMISSION).split(GROUP_SEPARATOR):
        if part.startswith("9N"):
            numbers.append(part[2:])
            code.pzn = _pzn_from_ppn(part[2:]) or code.pzn
        elif part.startswith("8P"):
            code.gtin = part[2:]
            code.pzn = code.pzn or _pzn_from_gtin(code.gtin)
        elif part.startswith("1T"):
            code.lot_number = part[2:]
        elif part.startswith("D"):
            code.expires_on = _expiry_date(part[1:])
        elif part.startswith("S"):
            code.serial = part[1:]
    return numbers


def _expiry_date(value: str) -> str | None:
    """Turn YYMMDD into a date; day 00 stands for the end of the month."""
    if not re.fullmatch(r"\d{6}", value):
        return None
    year, month, day = 2000 + int(value[:2]), int(value[2:4]), int(value[4:])
    try:
        if day:
            return date(year, month, day).isoformat()
        following = date(year + month // 12, month % 12 + 1, 1)
        # Checks the month as well: month 13 would otherwise wrap around.
        date(year, month, 1)
        return (following - timedelta(days=1)).isoformat()
    except ValueError:
        return None
