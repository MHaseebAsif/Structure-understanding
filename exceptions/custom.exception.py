class AppException(Exception):
    """Base application exception — all API errors inherit from this."""

    code: str = "APP_ERROR"

    def __init__(
        self,
        status_code: int,
        message: str,
        code: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.message = message
        self.code = code or type(self).code
        super().__init__(message)


class AuthenticationError(AppException):
    code = "AUTHENTICATION_ERROR"

    def __init__(self, message: str = "Authentication failed") -> None:
        super().__init__(401, message)


class AuthorizationError(AppException):
    code = "AUTHORIZATION_ERROR"

    def __init__(self, message: str = "Forbidden") -> None:
        super().__init__(403, message)


class CrmNotConnectedError(AuthorizationError):
    code = "CRM_NOT_CONNECTED"

    def __init__(
        self, message: str = "Connect your HubSpot CRM to continue"
    ) -> None:
        super().__init__(message)


class ValidationError(AppException):
    code = "VALIDATION_ERROR"

    def __init__(self, message: str = "Validation failed") -> None:
        super().__init__(422, message)


class NotFoundError(AppException):
    code = "NOT_FOUND"

    def __init__(self, message: str = "Resource not found") -> None:
        super().__init__(404, message)


class RateLimitError(AppException):
    code = "RATE_LIMIT_EXCEEDED"

    def __init__(self, message: str = "Rate limit exceeded") -> None:
        super().__init__(429, message)


class CostCeilingExceededError(AppException):
    code = "COST_CEILING_EXCEEDED"

    def __init__(self, message: str = "Cost ceiling exceeded") -> None:
        super().__init__(402, message)


class ExternalServiceError(AppException):
    code = "EXTERNAL_SERVICE_ERROR"

    def __init__(self, message: str = "External service failure") -> None:
        super().__init__(502, message)


class OtpExpiredError(AppException):
    code = "OTP_EXPIRED"

    def __init__(self, message: str = "OTP has expired") -> None:
        super().__init__(400, message)


class OtpInvalidError(AppException):
    code = "OTP_INVALID"

    def __init__(self, message: str = "Invalid OTP code") -> None:
        super().__init__(400, message)


class OtpMaxAttemptsError(AppException):
    code = "OTP_MAX_ATTEMPTS"

    def __init__(self, message: str = "Too many OTP attempts") -> None:
        super().__init__(429, message)
