"""Typed errors for the connector."""


class ConnectorError(Exception):
    """Base class for expected, reportable connector failures."""

    exit_code = 1


class ConfigError(ConnectorError):
    """Invalid command line or environment configuration."""


class ProtocolError(ConnectorError):
    """The API response did not match the documented contract."""


class PermanentHTTPError(ConnectorError):
    """An HTTP status the connector must not retry."""


class TransientExhaustedError(ConnectorError):
    """Transient failures persisted after the retry budget."""


class RateLimitExhaustedError(ConnectorError):
    """Rate limiting persisted after the retry budget."""


class RequestCapError(ConnectorError):
    """The run would exceed --max-requests."""


class MaxWaitError(ConnectorError):
    """A required wait exceeds --max-wait."""


class StoreError(ConnectorError):
    """DuckDB read or write failure."""
