"""Result caps share one range across Python slicing and SQLite LIMIT."""

MAX_LIMIT = 2**63 - 1


def validate_limit(value: int | str) -> int:
    """Parse a CLI count or validate an API count; zero requests no rows."""
    message = f"limit must be an integer between 0 and {MAX_LIMIT}"
    try:
        limit = int(value) if isinstance(value, str) else value
    except ValueError as exc:
        raise ValueError(message) from exc
    if type(limit) is not int or not 0 <= limit <= MAX_LIMIT:
        raise ValueError(message)
    return limit


def check_choice(label: str, value: object, choices: tuple[str, ...]) -> None:
    """Reject a value outside a closed vocabulary; ``None`` means "no filter".

    Args:
        label: What the value is, as the error names it (e.g. ``"drift posture"``).
        value: The caller's value, or ``None`` for an absent filter.
        choices: The allowed values, in the order the error lists them.

    Raises:
        ValueError: ``value`` is not ``None`` and not one of ``choices``.
    """
    if value is not None and value not in choices:
        raise ValueError(
            f"unknown {label} {value!r}; choose one of {', '.join(choices)}"
        )
