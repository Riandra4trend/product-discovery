from datetime import date

import pytest

from paperlane.domain.product import ColourMode, StockStatus
from paperlane.domain.units import (
    colour_matches,
    parse_colour_mode,
    parse_finish,
    parse_sides,
    parse_size,
    parse_stock,
    parse_weight,
)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("A4 (210 × 297 mm)", "A4"),
        ("US Letter, 8½ × 11 inches", "LETTER"),
        ("letter-size flyers", "LETTER"),
        ("8.5x11", "LETTER"),
        ("US Legal (8.5 × 14 in)", "LEGAL"),
        ("297 x 420 mm", "A3"),
        ("a newsletter in A5", "A5"),  # 'newsletter' is not 'letter'
    ],
)
def test_sizes_written_many_ways_resolve_to_one_code(text: str, code: str) -> None:
    size = parse_size(text)
    assert size is not None and size.code == code


def test_unknown_dimensions_become_a_custom_size_rather_than_a_guess() -> None:
    size = parse_size("10 x 15 cm")
    assert size is not None and size.code == "100X150MM"


@pytest.mark.parametrize("text", ["2 x 500 sheets", "big paper", ""])
def test_text_without_a_paper_size_yields_none(text: str) -> None:
    assert parse_size(text) is None


@pytest.mark.parametrize(
    ("text", "gsm", "converted"),
    [
        ("24 lb", 90, True),  # customer's table
        ("28#", 105, True),
        ("20 lb bond (75 gsm)", 75, False),  # a stated gsm wins over conversion
        ("90 g/m²", 90, False),
        ("16 lb", 60, True),  # outside the table: bond factor 3.76, rounded
    ],
)
def test_weights_normalise_to_gsm(text: str, gsm: int, converted: bool) -> None:
    weight = parse_weight(text)
    assert weight is not None
    assert (weight.gsm, weight.converted) == (gsm, converted)


def test_a_four_digit_number_is_not_a_weight() -> None:
    assert parse_weight("1000 g") is None


@pytest.mark.parametrize(
    ("text", "sides", "mode"),
    [
        ("4/0", 1, ColourMode.FULL_COLOUR),
        ("4/4", 2, ColourMode.FULL_COLOUR),
        ("1/1", 2, ColourMode.BLACK_AND_WHITE),
        ("one side, colour", 1, ColourMode.FULL_COLOUR),
        ("both sides, b&w", 2, ColourMode.BLACK_AND_WHITE),
        ("4/0 or 4/4", None, ColourMode.FULL_COLOUR),  # contradictory sides: ask, don't pick
        ("coloured paper", None, None),  # a paper colour, not a print colour
    ],
)
def test_print_options(text: str, sides: int | None, mode: ColourMode | None) -> None:
    assert parse_sides(text) == sides
    assert parse_colour_mode(text) == mode


def test_specific_finish_wins_over_generic_wording() -> None:
    assert parse_finish("a smooth matte finish") == "matte"
    assert parse_finish("high-gloss finish") == "gloss"


@pytest.mark.parametrize(
    ("text", "status", "restock"),
    [
        (
            "Out of stock — expected back 12 November 2026",
            StockStatus.OUT_OF_STOCK,
            date(2026, 11, 12),
        ),
        ("Discontinued", StockStatus.DISCONTINUED, None),
        ("In stock", StockStatus.IN_STOCK, None),
        ("Ask our team", StockStatus.UNKNOWN, None),  # unknown is never quoted as available
    ],
)
def test_stock_wording(text: str, status: StockStatus, restock: date | None) -> None:
    assert parse_stock(text) == (status, restock)


@pytest.mark.parametrize(
    ("requested", "offered", "matches"),
    [
        ("blue", "pastel blue", True),
        ("white", "bright white", True),
        ("bright white", "white", False),
        ("red", "assorted brights", False),
        ("bright", "assorted brights", True),
    ],
)
def test_colour_matching_is_token_containment(requested: str, offered: str, matches: bool) -> None:
    assert colour_matches(requested, offered) is matches
