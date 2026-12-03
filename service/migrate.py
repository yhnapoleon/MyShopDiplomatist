"""Prepare the shared database before starting API and refund workers together."""

from .case_store import CaseStore
from .db import initialise
from .knowledge_store import initialize_knowledge


def migrate():
    initialise()
    store = CaseStore()
    try:
        store.migrate()
        initialize_knowledge()
    finally:
        store.close()


if __name__ == "__main__":
    migrate()
