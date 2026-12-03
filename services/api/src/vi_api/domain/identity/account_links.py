from typing import Protocol
from uuid import UUID


class AccountLinkRepository(Protocol):
    async def invite(self, org_id: UUID, email: str, role: str, token_hash: bytes) -> None: ...

    async def invitation_email(self, token_hash: bytes) -> str | None: ...

    async def accept(
        self, token_hash: bytes, password_hash: str | None, existing_hash: str | None = None
    ) -> None:
        """Consume the invite. An existing account joins only when existing_hash matches."""

    async def request_reset(self, email: str, token_hash: bytes) -> bool: ...

    async def reset(self, token_hash: bytes, password_hash: str) -> None: ...


class AccountLinkMail(Protocol):
    @property
    def configured(self) -> bool: ...

    async def send_invite(self, email: str, token: str) -> None: ...

    async def send_reset(self, email: str, token: str) -> None: ...
