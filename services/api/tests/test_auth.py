from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from vi_api.app.identity.sign_in import SignIn
from vi_api.bootstrap import app
from vi_api.config.settings import Settings
from vi_api.container import get_identity_repository, get_settings, get_sign_in
from vi_api.domain.identity.models import CurrentUser, Membership
from vi_api.infrastructure.identity.passwords import ScryptPasswordVerifier, hash_password
from vi_api.interfaces.http.dependencies.identity import require_organisation_access
from vi_api.interfaces.http.errors import ApiError


@pytest.mark.parametrize("origin", ["http://127.0.0.1:3000", "https://inspection.example.com"])
def test_password_login_session_logout_and_rate_limit(origin):
    organisation = Membership(uuid4(), "Example", "owner")
    user = CurrentUser(uuid4(), "Test User", None, [organisation])
    password = "test password for the suite"
    hashed = hash_password(password)
    sessions = set()
    attempts = {}

    class Repository:
        async def record_sign_in_attempt(self, bucket):
            attempts[bucket] = attempts.get(bucket, 0) + 1
            return attempts[bucket]

        async def get_password_credential(self, email):
            return (user.id, hashed) if email == "owner@example.test" else None

        async def create_session(self, user_id, token_hash, previous_hash=None, *, expected_hash):
            assert user_id == user.id and expected_hash == hashed
            sessions.discard(previous_hash)
            sessions.add(token_hash)
            return True

        async def get_current_user(self, token_hash):
            return user if token_hash in sessions else None

        async def revoke_session(self, token_hash):
            sessions.discard(token_hash)

    repo = Repository()
    app.dependency_overrides.update(
        {
            get_settings: lambda: Settings(app_origin=origin),
            get_identity_repository: lambda: repo,
            get_sign_in: lambda: SignIn(repo, ScryptPasswordVerifier()),
        }
    )
    try:
        client = TestClient(app, base_url=origin)
        headers = {"Origin": origin}
        login = "/api/v1/auth/login"
        payload = {"email": "OWNER@example.test", "password": password}
        assert client.get("/api/v1/auth/me").status_code == 401
        assert client.post(login, json=payload).status_code == 403
        bad = client.post(login, json={**payload, "password": "wrong"}, headers=headers)
        unknown = client.post(
            login, json={**payload, "email": "nobody@example.test"}, headers=headers
        )
        assert bad.status_code == unknown.status_code == 401
        assert bad.json() == unknown.json()
        response = client.post(login, json=payload, headers=headers)
        assert response.status_code == 204
        cookie = response.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=strict" in cookie
        if origin.startswith("https:"):
            assert cookie.startswith("__Host-viweb_session=") and "Secure" in cookie
        assert client.get("/api/v1/auth/me").json()["id"] == str(user.id)
        assert require_organisation_access(organisation.org_id, user) == organisation
        with pytest.raises(ApiError) as error:
            require_organisation_access(uuid4(), user)
        assert error.value.status_code == 403
        assert client.post("/api/v1/auth/logout", headers=headers).status_code == 204
        assert client.get("/api/v1/auth/me").status_code == 401
        assert not sessions
        for bucket in attempts:
            attempts[bucket] = 8
        assert client.post(login, json=payload, headers=headers).status_code == 429
    finally:
        app.dependency_overrides.clear()


def test_signup_creates_owner_with_valid_origin(monkeypatch):
    from vi_api.app.identity.sign_up import SignUp
    from vi_api.container import get_sign_up
    from vi_api.infrastructure.identity.passwords import ScryptPasswordHasher

    origin = "http://127.0.0.1:3000"
    calls = []

    class FakeAccounts:
        async def provision_owner(self, email, organisation, password_hash):
            assert await ScryptPasswordVerifier().verify("test signup password", password_hash)
            calls.append((email, organisation))

    attempts = []

    class FakeLimits:
        async def record_sign_in_attempt(self, bucket):
            attempts.append(bucket)
            return len(attempts)

    monkeypatch.setitem(
        app.dependency_overrides,
        get_sign_up,
        lambda: SignUp(FakeAccounts(), ScryptPasswordHasher(), FakeLimits()),
    )
    monkeypatch.setitem(
        app.dependency_overrides,
        get_settings,
        lambda: Settings(app_origin=origin),
    )
    with TestClient(app, base_url=origin) as client:
        url = "/api/v1/auth/signup"
        payload = {
            "email": "OWNER@example.test",
            "password": "test signup password",
            "organisation": " Example Factory ",
        }
        assert client.post(url, json=payload).status_code == 403
        headers = {"Origin": origin}
        assert client.post(url, headers=headers, json=payload).status_code == 204
        assert client.get("/api/v1/auth/me").status_code == 401
        attempts.extend([b"earlier"] * 10)
        limited = client.post(url, headers=headers, json=payload)
        assert limited.status_code == 429
        assert limited.json()["error"]["code"] == "sign_in_rate_limited"
    assert calls == [("owner@example.test", "Example Factory")]


class FakeInvitations:
    def __init__(self, email):
        self.email = email
        self.accepted = []

    async def invitation_email(self, token_hash):
        return self.email

    async def accept(self, token_hash, password_hash, existing_hash=None):
        self.accepted.append((password_hash, existing_hash))


class FakeIdentity:
    def __init__(self, credential):
        self.credential = credential

    async def record_sign_in_attempt(self, bucket):
        return 1

    async def get_password_credential(self, email):
        return self.credential


def account_links(invitations, identity):
    from vi_api.app.identity.account_links import AccountLinks
    from vi_api.infrastructure.identity.passwords import ScryptPasswordHasher

    return AccountLinks(
        invitations, identity, ScryptPasswordHasher(), None, ScryptPasswordVerifier()
    )


def test_invitation_for_existing_account_requires_its_password():
    import asyncio

    from vi_api.domain.errors import InvalidInput

    stored = hash_password("the real account password")
    invitations = FakeInvitations("alice@example.test")
    service = account_links(invitations, FakeIdentity((uuid4(), stored)))
    token = "t" * 43
    with pytest.raises(InvalidInput) as missing:
        asyncio.run(service.accept(token, None, "1.2.3.4"))
    assert missing.value.code == "account_password_required"
    with pytest.raises(InvalidInput) as wrong:
        asyncio.run(service.accept(token, "an attacker chosen password", "1.2.3.4"))
    assert wrong.value.code == "invitation_rejected"
    assert invitations.accepted == []
    asyncio.run(service.accept(token, "the real account password", "1.2.3.4"))
    assert invitations.accepted == [(None, stored)]


def test_invitation_for_new_account_sets_the_password():
    import asyncio

    from vi_api.domain.errors import InvalidInput

    invitations = FakeInvitations("bob@example.test")
    service = account_links(invitations, FakeIdentity(None))
    asyncio.run(service.accept("t" * 43, "a brand new password", "1.2.3.4"))
    [(password_hash, existing)] = invitations.accepted
    assert existing is None
    assert asyncio.run(ScryptPasswordVerifier().verify("a brand new password", password_hash))
    invitations.email = None
    with pytest.raises(Exception) as expired:
        asyncio.run(service.accept("t" * 43, "a brand new password", "1.2.3.4"))
    assert expired.value.code == "not_found" and not isinstance(expired.value, InvalidInput)


def test_failed_logins_from_one_source_do_not_lock_out_another():
    import asyncio

    from vi_api.domain.identity.ports import SignInRateLimited

    password = "the account owner password"
    hashed = hash_password(password)
    user_id = uuid4()
    attempts = {}

    class Repository:
        async def record_sign_in_attempt(self, bucket):
            attempts[bucket] = attempts.get(bucket, 0) + 1
            return attempts[bucket]

        async def get_password_credential(self, email):
            return (user_id, hashed)

        async def create_session(self, user_id, token_hash, previous_hash=None, *, expected_hash):
            return True

    sign_in = SignIn(Repository(), ScryptPasswordVerifier())
    for _ in range(8):
        with pytest.raises(Exception):
            asyncio.run(sign_in.execute("victim@example.test", "guess", "6.6.6.6", None))
    with pytest.raises(SignInRateLimited):
        asyncio.run(sign_in.execute("victim@example.test", password, "6.6.6.6", None))
    assert asyncio.run(sign_in.execute("victim@example.test", password, "10.0.0.1", None))
