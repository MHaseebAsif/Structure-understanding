from typing import Any, Generic, TypeVar

from tortoise.models import Model

T = TypeVar("T", bound=Model)


class BaseRepository(Generic[T]):
    """Generic Tortoise CRUD — inject the model class via the constructor."""

    def __init__(self, model: type[T]) -> None:
        self.model = model

    async def create(self, **kwargs: Any) -> T:
        return await self.model.create(**kwargs)

    async def get_by_id(self, id: int) -> T | None:
        return await self.model.get_or_none(id=id)

    async def update(self, id: int, **kwargs: Any) -> T | None:
        obj = await self.get_by_id(id)
        if obj is None:
            return None
        obj.update_from_dict(kwargs)
        await obj.save()
        return obj

    async def delete(self, id: int) -> bool:
        deleted_count = await self.model.filter(id=id).delete()
        return deleted_count > 0

    async def list(self, *, offset: int = 0, limit: int = 100) -> list[T]:
        return await self.model.all().offset(offset).limit(limit)
