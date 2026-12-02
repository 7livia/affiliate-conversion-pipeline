"""Two kinds of failure, because they need opposite responses.

TemporaryError: worth trying again (timeouts, outages, rate limits,
    a server that isn't up yet).
PermanentError: retrying can't help and would hide the problem
    (wrong credentials, a portal whose layout changed). These need a person.
"""


class SourceError(Exception):
    retryable = False


class TemporaryError(SourceError):
    retryable = True


class PermanentError(SourceError):
    retryable = False
