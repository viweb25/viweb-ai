"""Workspace permissions and lifecycle of edge camera capture requests."""

import logging
from secrets import token_urlsafe

from vi_api.app.identity.sign_in import token_hash
from vi_api.domain.errors import Conflict, DomainError, InvalidInput, NotFound, PermissionDenied
from vi_api.domain.identity.models import Membership


def manage(member: Membership):
    if member.role not in {"owner", "admin"}:
        raise PermissionDenied("A workspace administrator is required.")


class CameraService:
    def __init__(self, cameras):
        self.cameras = cameras

    async def list_for_org(self, member):
        return await self.cameras.list_for_org(member.org_id)

    async def register(self, member, user, name, source):
        manage(member)
        if not name.strip():
            raise InvalidInput("Enter a camera name.")
        row = await self.cameras.register(member.org_id, user, name.strip(), source)
        if not row:
            raise Conflict("Choose a different camera name.")
        return dict(row)

    async def remove(self, member, camera):
        manage(member)
        await self.cameras.remove(member.org_id, camera)

    async def issue(self, member, camera, user):
        manage(member)
        code = token_urlsafe(24)
        if not await self.cameras.issue(member.org_id, camera, user, token_hash(code)):
            raise NotFound("Camera not found.")
        return code

    async def pair(self, org, camera, code_hash):
        token = token_urlsafe(32)
        row = await self.cameras.pair(org, camera, code_hash, token_hash(token))
        return {"token": token, "source": row.source} if row else None

    async def configure(self, member, camera, user, program, revision, interval):
        manage(member)
        if interval and (interval < 10 or not program):
            raise InvalidInput(
                "Select a published inspection and an interval of at least 10 seconds."
            )
        if program and not await self.cameras.published(member.org_id, program, revision):
            raise Conflict("Refresh and select a published inspection.")
        row = await self.cameras.configure(member.org_id, camera, program, revision, user, interval)
        if not row:
            raise NotFound("Camera not found.")
        return dict(row)

    async def capture(self, member, camera, inspect, user):
        if member.role not in {"owner", "admin", "operator"}:
            raise PermissionDenied("Read-only workspace access.")
        row = await self.cameras.capture(member.org_id, camera, inspect, user)
        if not row:
            raise Conflict("Check the connection, inspection assignment and pending capture.")
        return dict(row)

    async def preview(self, member, camera):
        row = await self.cameras.preview(member.org_id, camera)
        if not row or not row.preview:
            raise NotFound("No snapshot yet.")
        return bytes(row.preview)

    async def heartbeat(self, org, camera, device, ready):
        return await self.cameras.heartbeat(org, camera, device, ready)

    async def upload(self, org, camera, device, ticket, image, runs):
        # Claim before inference so an interrupted upload cannot repeat a logged inspection.
        row = await self.cameras.claim(org, camera, device, image, ticket)
        if not row:
            raise Conflict("Expired or already processed capture.")
        if not row.inspect:
            return {"status": "captured"}
        run = None
        try:
            member = await self.cameras.active_member(row.requested_by, org)
            if not member or not row.program_id or not row.revision:
                raise PermissionDenied("Check workspace access and published inspection.")
            run = await runs.inspect(
                Membership(org, "", member.role),
                row.requested_by,
                row.program_id,
                image,
                expected_revision=row.revision,
                camera=(camera, row.name),
            )
        except DomainError as exc:
            message = exc.message
        except Exception:
            logging.getLogger("vi_api").exception("Camera inspection failed")
            message = "Inspection unavailable. Check the server before restarting."
        else:
            message = None
        await self.cameras.complete(
            org, camera, device, message, run.id if run else None, bool(run), row.deadline
        )
        return {"status": run.decision if run else "HOLD", "run": run.id if run else None}
