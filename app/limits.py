"""Who is calling, and how often they may upload.

The counts live in memory: a restart forgets them, and two server processes would each count
separately. So run one process. The daily cap on model calls is in the database (store.py).
"""
import ipaddress
import time
from collections import deque
from threading import Lock

from fastapi import Request

from app import config

HOUR = 3600


def client_address(request: Request) -> str:
    """Behind a proxy, every connection comes from the proxy, which adds the caller's address to the
    END of X-Forwarded-For. Anything further left was sent by the caller and may be invented, so we
    count from the right: 1 proxy -> last entry, 2 proxies -> the one before it."""
    address = request.client.host if request.client else "unknown"
    if config.PROXY_HOPS:
        entries = request.headers.get("x-forwarded-for", "").split(",")
        if len(entries) >= config.PROXY_HOPS:
            address = entries[-config.PROXY_HOPS].strip()
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return "unknown"  # everyone we can't identify shares one limit
    if ip.version == 6:  # one home connection owns a whole /64 block of addresses, so count the block
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return address


class UploadLimiter:
    """Sliding window: at most `per_hour` uploads by one client in any 60 minutes."""

    def __init__(self, per_hour: int):
        self.per_hour = per_hour
        self.times: dict[str, deque[float]] = {}  # client -> when their recent uploads happened, oldest first
        self.lock = Lock()  # uploads run in several threads

    def seconds_to_wait(self, client: str, now: float | None = None) -> int:
        """0 means go ahead, and counts this upload."""
        now = time.monotonic() if now is None else now
        with self.lock:
            # Forget clients whose newest upload is over an hour old, or the dict would grow forever.
            self.times = {c: t for c, t in self.times.items() if t[-1] > now - HOUR}
            recent = self.times.get(client, deque())
            while recent and recent[0] <= now - HOUR:
                recent.popleft()
            if len(recent) >= self.per_hour:
                return int(recent[0] + HOUR - now) + 1
            recent.append(now)
            self.times[client] = recent
            return 0
