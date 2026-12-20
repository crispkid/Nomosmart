"""CHG-604 LAYOUT604-001: rebuild the search indexes of every Embedding Profile in the scale layout (layout 3).

The worker runs the same job from Beat about every 10 minutes after an upgrade to migration 083, so running this
command is optional: it starts the work at once and waits for it. Search keeps using the old indexes until each
profile has been rebuilt and verified; no model is called (the vectors come from PostgreSQL). Safe to run again.

Usage (inside the backend container, shell access required):
    python -m app.deployment.rebuild_search_indexes
Prints counts only."""
from __future__ import annotations

import json

from app.core.config import get_settings
from app.db.session import get_direct_session_factory
from app.domain.index_layout_upgrade import upgrade_index_layouts


def main() -> int:
    totals = upgrade_index_layouts(get_direct_session_factory(), get_settings())  # CHG-614 DIRECT614-001
    print(json.dumps(totals))
    return 1 if totals["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
