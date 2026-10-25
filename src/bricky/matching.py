from collections import Counter
from dataclasses import dataclass

PartKey = tuple[str, int]  # (part_num, colour_id)


@dataclass(frozen=True)
class SetCheck:
    required_total: int
    missing: Counter

    @property
    def missing_total(self) -> int:
        return sum(self.missing.values())

    @property
    def buildable(self) -> bool:
        return self.missing_total == 0

    @property
    def completion(self) -> float:
        if self.required_total == 0:
            return 1.0
        return (self.required_total - self.missing_total) / self.required_total


def check_set(
    required: Counter, owned: Counter, ignore_colour: bool = False
) -> SetCheck:
    """Compare what a set needs with what is owned.

    With ignore_colour, bricks left over after exact matches may stand in
    for any missing colour of the same part.
    """
    exact = {key: min(qty, owned[key]) for key, qty in required.items()}
    missing = Counter({key: qty - exact[key] for key, qty in required.items()})

    if ignore_colour:
        spare = Counter()
        for (part, colour), qty in owned.items():
            spare[part] += qty - exact.get((part, colour), 0)
        for key in sorted(missing):
            part = key[0]
            used = min(missing[key], spare[part])
            missing[key] -= used
            spare[part] -= used

    return SetCheck(
        required_total=sum(required.values()),
        missing=+missing,
    )
