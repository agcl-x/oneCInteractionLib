class OneCError(Exception):
    """Base error of the library (COM failure, no connection, 1C refused the operation)."""


class ReadOnlyError(OneCError):
    """Raised by write methods when Connection is in read_only mode (raised before any call to 1C)."""


class NotFoundError(OneCError):
    """Raised when a referenced 1C object (product, counterparty, warehouse, document...) does not exist."""


class ValidationError(OneCError):
    """Raised when input data fails validation. `l_errors` holds all messages, `d_existing` an optional pointer to a conflicting object."""

    def __init__(self, s_messageIn: str, l_errorsIn: list = None, d_existingIn: dict = None):
        super().__init__(s_messageIn)
        self.l_errors = l_errorsIn if l_errorsIn is not None else [s_messageIn]
        self.d_existing = d_existingIn
