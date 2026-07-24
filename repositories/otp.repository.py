from datetime import datetime, timezone

from models.otp_code import OtpCode
from repositories.base_repository import BaseRepository


class OtpRepository(BaseRepository[OtpCode]):
    def __init__(self) -> None:
        super().__init__(OtpCode)

    async def find_latest_active(self, user_id: int, purpose: str) -> OtpCode | None:
        return (
            await self.model.filter(
                user_id=user_id,
                purpose=purpose,
                consumed_at=None,
            )
            .order_by("-created_at")
            .first()
        )

    async def mark_consumed(self, otp: OtpCode) -> OtpCode:
        otp.consumed_at = datetime.now(timezone.utc)
        await otp.save()
        return otp

    async def increment_attempts(self, otp: OtpCode) -> OtpCode:
        otp.attempts += 1
        await otp.save()
        return otp
