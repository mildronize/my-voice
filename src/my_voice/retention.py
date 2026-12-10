"""Purge by age (design D20)."""
from .config import Retention
from .store import Store

DAY = 86400


def purge(store: Store, retention: Retention, now: float):
    store.purge(now, now - retention.sent_days * DAY, now - retention.unsent_days * DAY)
