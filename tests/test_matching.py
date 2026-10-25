from collections import Counter

from bricky.matching import check_set

BRICK_2X4 = "3001"
PLATE_1X1 = "3024"
RED, BLUE = 4, 1


def test_fully_buildable_when_owned_covers_required():
    required = Counter({(BRICK_2X4, RED): 2})
    owned = Counter({(BRICK_2X4, RED): 5})

    result = check_set(required, owned)

    assert result.buildable
    assert result.completion == 1.0
    assert result.missing == Counter()


def test_reports_shortfall_per_part_and_colour():
    required = Counter({(BRICK_2X4, RED): 4, (PLATE_1X1, BLUE): 2})
    owned = Counter({(BRICK_2X4, RED): 1})

    result = check_set(required, owned)

    assert not result.buildable
    assert result.missing == Counter({(BRICK_2X4, RED): 3, (PLATE_1X1, BLUE): 2})
    assert result.completion == 1 / 6


def test_surplus_of_one_part_does_not_cover_another():
    required = Counter({(BRICK_2X4, RED): 2, (PLATE_1X1, RED): 2})
    owned = Counter({(BRICK_2X4, RED): 10})

    result = check_set(required, owned)

    assert result.missing == Counter({(PLATE_1X1, RED): 2})
    assert result.completion == 0.5


def test_colour_must_match_by_default():
    required = Counter({(BRICK_2X4, RED): 2})
    owned = Counter({(BRICK_2X4, BLUE): 2})

    assert not check_set(required, owned).buildable


def test_ignore_colour_pools_owned_across_colours():
    required = Counter({(BRICK_2X4, RED): 3})
    owned = Counter({(BRICK_2X4, BLUE): 2, (BRICK_2X4, RED): 1})

    result = check_set(required, owned, ignore_colour=True)

    assert result.buildable


def test_ignore_colour_still_reports_shortfall():
    required = Counter({(BRICK_2X4, RED): 3})
    owned = Counter({(BRICK_2X4, BLUE): 1})

    result = check_set(required, owned, ignore_colour=True)

    assert result.missing == Counter({(BRICK_2X4, RED): 2})


def test_empty_requirement_is_trivially_buildable():
    result = check_set(Counter(), Counter())

    assert result.buildable
    assert result.completion == 1.0
