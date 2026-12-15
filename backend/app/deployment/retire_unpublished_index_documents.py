"""CHG-602 SCOPE602-003: remove published-index documents that are not the live version of their document.

Before CHG-602 the published index kept every version ever published (and the documents of failed publishes);
searches hid them with a list of live version ids. Run once after upgrading to migration 081, and again whenever the
index may have drifted (it only writes missing live chunks and deletes the rest, so repeating it changes nothing).

Usage (inside the backend container, shell access required):
    python -m app.deployment.retire_unpublished_index_documents
Prints counts only."""
from __future__ import annotations

import json

from app.core.config import get_settings
from app.db.session import get_session_factory
from app.domain.published_index_reconcile import retire_unpublished_index_documents


def main() -> int:
    totals = retire_unpublished_index_documents(get_session_factory(), get_settings())
    print(json.dumps(totals))
    return 1 if totals["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
