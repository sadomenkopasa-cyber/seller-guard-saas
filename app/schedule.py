import time
from datetime import datetime, timedelta, timezone

from .db import Watch


def monday(now):
    moscow = timezone(timedelta(hours=3))
    dt = datetime.fromtimestamp(now, moscow)
    due = (dt + timedelta(days=(-dt.weekday()) % 7)).replace(hour=9, minute=0, second=0, microsecond=0)
    if due <= dt:
        due += timedelta(days=7)
    return int(due.timestamp())


def new_watch(uid):
    now = int(time.time())
    return Watch(store_id=uid, next_audit=now + 14400, next_report=monday(now))
