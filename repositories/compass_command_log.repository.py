from datetime import datetime, timedelta, timezone
from typing import Any

from config.constants import CompassCommandStatus
from models.compass_command_log import CompassCommandLog
from repositories.base_repository import BaseRepository


class CompassCommandLogRepository(BaseRepository[CompassCommandLog]):
    def __init__(self) -> None:
        super().__init__(CompassCommandLog)

    async def find_by_id_and_tenant(
        self, tenant_id: int, id: int
    ) -> CompassCommandLog | None:
        return await self.model.get_or_none(id=id, tenant_id=tenant_id)

    async def find_actively_narrating_pipeline_ids(
        self, tenant_id: int, *, max_age: timedelta = timedelta(minutes=45)
    ) -> set[int]:
        """
        Pipeline runs Compass hasn't fully wrapped up yet from the user's
        point of view, even if the underlying pipeline itself has already
        finished — either it's still mid-narration (real work lags the raw
        DB status by up to 15-20s, ~1-2s of ElevenLabs synthesis per line),
        or it finished and is now waiting on an unanswered question (e.g.
        "should I send outreach?"). "Is this still going" has to ask this
        state, not just PipelineRun.status.

        `max_age` bounds this to genuinely recent activity — without it, a
        confirmation question the user never answered (or an orphaned
        command whose follow-task died) stays IN_PROGRESS/
        AWAITING_CONFIRMATION forever and would keep reporting itself as
        "currently happening" days later, crowding out what's actually
        running right now.
        """
        cutoff = datetime.now(timezone.utc) - max_age
        rows = await self.model.filter(
            tenant_id=tenant_id,
            status__in=[
                CompassCommandStatus.IN_PROGRESS,
                CompassCommandStatus.AWAITING_CONFIRMATION,
            ],
            pipeline_run_id__isnull=False,
            created_at__gte=cutoff,
        )
        return {row.pipeline_run_id for row in rows}

    async def find_latest_awaiting_confirmation(
        self, tenant_id: int
    ) -> CompassCommandLog | None:
        return (
            await self.model.filter(
                tenant_id=tenant_id,
                status=CompassCommandStatus.AWAITING_CONFIRMATION,
            )
            .order_by("-created_at", "-id")
            .first()
        )

    async def find_latest_awaiting_clarification(
        self, tenant_id: int
    ) -> CompassCommandLog | None:
        return (
            await self.model.filter(
                tenant_id=tenant_id,
                status=CompassCommandStatus.AWAITING_CLARIFICATION,
            )
            .order_by("-created_at", "-id")
            .first()
        )

    async def set_pending_action(
        self, id: int, pending_action: dict[str, Any] | None
    ) -> CompassCommandLog | None:
        log = await self.get_by_id(id)
        if log is None:
            return None
        log.pending_action = pending_action
        await log.save()
        return log

    async def find_unannounced_completions(
        self, tenant_id: int
    ) -> list[CompassCommandLog]:
        """Finished pipeline runs whose outcome hasn't been surfaced in a
        spoken_reply yet — lets Compass catch the user up unprompted on its
        next reply instead of waiting to be asked."""
        return (
            await self.model.filter(
                tenant_id=tenant_id,
                status__in=[
                    CompassCommandStatus.COMPLETED,
                    CompassCommandStatus.FAILED,
                ],
                pipeline_run_id__isnull=False,
                announced_at__isnull=True,
            )
            .order_by("created_at")
        )

    async def mark_announced(self, id: int) -> None:
        log = await self.get_by_id(id)
        if log is None:
            return
        log.announced_at = datetime.now(timezone.utc)
        await log.save()

    async def update_status(
        self,
        id: int,
        status: CompassCommandStatus | str,
        *,
        matched_capability: str | None = None,
        pipeline_run_id: int | None = None,
        completed_at: datetime | None = None,
    ) -> CompassCommandLog | None:
        log = await self.get_by_id(id)
        if log is None:
            return None

        status_value = (
            status
            if isinstance(status, CompassCommandStatus)
            else CompassCommandStatus(str(status))
        )
        history: list[Any] = list(log.status_history or [])
        history.append(
            {
                "status": status_value.value,
                "at": datetime.now(timezone.utc).isoformat(),
            }
        )
        log.status = status_value
        log.status_history = history
        if matched_capability is not None:
            log.matched_capability = matched_capability
        if pipeline_run_id is not None:
            log.pipeline_run_id = pipeline_run_id
        if completed_at is not None:
            log.completed_at = completed_at
        elif status_value in {
            CompassCommandStatus.COMPLETED,
            CompassCommandStatus.FAILED,
            CompassCommandStatus.UNRECOGNIZED,
        }:
            log.completed_at = datetime.now(timezone.utc)
        await log.save()
        return log

    async def list_by_tenant(
        self, tenant_id: int, *, offset: int = 0, limit: int = 50
    ) -> list[CompassCommandLog]:
        return (
            await self.model.filter(tenant_id=tenant_id)
            .offset(offset)
            .limit(limit)
            .order_by("-created_at", "-id")
        )

    async def count_by_tenant(self, tenant_id: int) -> int:
        return await self.model.filter(tenant_id=tenant_id).count()
