from vi_api.app.identity.sign_in import token_hash
from vi_api.domain.identity.ports import (
    AccountRepository,
    IdentityRepository,
    PasswordHasher,
    SignInRateLimited,
)

SIGNUPS_PER_SOURCE = 10


class SignUp:
    """Create a new workspace with the signing-up user as its owner."""

    def __init__(
        self, accounts: AccountRepository, passwords: PasswordHasher, limits: IdentityRepository
    ):
        self.accounts = accounts
        self.passwords = passwords
        self.limits = limits

    async def execute(self, email: str, password: str, organisation: str, source: str) -> None:
        # Each signup costs a slow password hash, so bound how often one source may try.
        bucket = token_hash(f"signup:{source}")
        if await self.limits.record_sign_in_attempt(bucket) > SIGNUPS_PER_SOURCE:
            raise SignInRateLimited
        password_hash = await self.passwords.hash(password)
        await self.accounts.provision_owner(
            email.strip().lower(), organisation.strip(), password_hash
        )
