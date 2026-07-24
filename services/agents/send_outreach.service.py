"""Real SMTP send for Echo's drafted touch_1 — confirmation-gated by Compass."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone

from config.constants import FlagColor, OutreachStatus
from exceptions.custom_exception import ExternalServiceError
from repositories import LeadRepository
from utils.logger import get_logger

logger = get_logger("leadforge.send_outreach")


@dataclass
class SendResult:
    sent: int = 0
    skipped_no_email: int = 0
    failed: int = 0


class OutreachSendService:
    """Sends Echo's touch_1 draft via the operator's configured SMTP account."""

    def __init__(self, *, lead_repo: LeadRepository, email_service=None) -> None:
        self._leads = lead_repo
        self._email_service = email_service

    def _email(self):
        if self._email_service is not None:
            return self._email_service
        from services import build_email_service

        return build_email_service()

    async def send_touch_one(
        self, *, pipeline_run_id: int, lead_ids: list[int] | None = None
    ) -> SendResult:
        """
        Sends touch_1 to every drafted, sendable lead in the pipeline, or —
        when ``lead_ids`` is given — only to that explicit subset (the rest
        are left untouched as drafts, e.g. after the user picked specific
        leads to send to).
        """
        result = SendResult()
        email_service = self._email()
        wanted = set(lead_ids) if lead_ids is not None else None

        for flag in (FlagColor.GREEN, FlagColor.YELLOW):
            leads = await self._leads.list_by_pipeline(pipeline_run_id, flag=flag)
            for lead in leads:
                if wanted is not None and lead.id not in wanted:
                    continue
                if lead.outreach_status != OutreachStatus.DRAFTED or not lead.sequence:
                    continue

                if not lead.contact_email:
                    lead.outreach_status = OutreachStatus.SKIPPED_NO_EMAIL
                    await lead.save()
                    result.skipped_no_email += 1
                    continue

                touch_1 = (lead.sequence or {}).get("touch_1") or {}
                subject = str(touch_1.get("subject") or f"Reaching out to {lead.company_name}")
                body = str(touch_1.get("body") or "")

                try:
                    await asyncio.to_thread(
                        email_service.send, lead.contact_email, subject, body
                    )
                except ExternalServiceError:
                    logger.warning(
                        "outreach send failed lead_id=%s pipeline_run_id=%s",
                        lead.id,
                        pipeline_run_id,
                    )
                    lead.outreach_status = OutreachStatus.FAILED
                    await lead.save()
                    result.failed += 1
                    continue

                lead.outreach_status = OutreachStatus.SENT
                lead.outreach_sent_at = datetime.now(timezone.utc)
                await lead.save()
                result.sent += 1

        return result


def build_outreach_send_service() -> OutreachSendService:
    return OutreachSendService(lead_repo=LeadRepository())
