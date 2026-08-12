MIN_CONCURRENCY = 1
MAX_CONCURRENCY = 50
DEFAULT_CONCURRENCY = 1


def clamp_concurrency(value, default=DEFAULT_CONCURRENCY):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = int(default)
    return max(MIN_CONCURRENCY, min(parsed, MAX_CONCURRENCY))
