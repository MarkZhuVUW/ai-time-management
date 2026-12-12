"""Bound local request resources and redact authentication failures."""
import threading
import time
from collections import deque

class RateGate:
    """Global loopback failed-auth gate; bounded storage, injectable monotonic clock."""
    def __init__(self,limit=12,window=60,clock=None):
        self.limit=limit;self.window=window;self.clock=clock or time.monotonic
        self.failures=deque(maxlen=limit);self.lock=threading.Lock()
    def _prune(self):
        now=self.clock()
        while self.failures and self.failures[0]<=now-self.window: self.failures.popleft()
        return now
    def blocked(self):
        with self.lock:
            self._prune()
            return len(self.failures)>=self.limit
    def fail(self):
        with self.lock: self.failures.append(self._prune())
