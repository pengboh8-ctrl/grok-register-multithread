from __future__ import annotations

import math
from typing import List, Sequence, Tuple, TypeVar


T = TypeVar("T")


def paginate_rows(rows: Sequence[T], page: int, page_size: int) -> Tuple[int, int, List[T]]:
    size = max(1, int(page_size))
    total_pages = max(1, math.ceil(len(rows) / size))
    current_page = max(1, min(int(page), total_pages))
    start = (current_page - 1) * size
    return current_page, total_pages, list(rows[start : start + size])
