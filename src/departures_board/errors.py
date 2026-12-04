"""Errors a board provider can raise. The service maps each to a polling behaviour."""


class FeedError(Exception):
    """Timeout, connection error or bad JSON: skip the poll, keep state."""


class NotConfiguredError(FeedError):
    """A board kind has no URL configured (e.g. arrivals before its product is subscribed)."""


class AuthError(FeedError):
    """401/403: the key is wrong or the subscription lapsed. Stop polling until the key changes."""


class BackoffError(FeedError):
    """429/5xx: back off 2, 4, 8 minutes, capped at 15, reset on success."""
