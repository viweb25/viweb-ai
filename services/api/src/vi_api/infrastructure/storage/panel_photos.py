"""Immutable JPEGs in the existing backed-up workspace photo volume."""

from pathlib import Path
from uuid import UUID

from anyio import to_thread

from vi_api.domain.errors import Unavailable
from vi_api.infrastructure.storage.training_files import _tree_size, _write_once


class PanelPhotos:
    def __init__(self, directory: str):
        self.root = Path(directory) if directory else None

    def path(self, org: UUID, panel: UUID, digest: str) -> Path:
        if not self.root:
            raise Unavailable("Panel storage is unavailable")
        return self.root / str(org) / "panels" / str(panel) / f"{digest}.jpg"

    async def upload(self, org, panel, digest, image, limit):
        path = self.path(org, panel, digest)

        def write():
            if path.is_file():
                return True
            if _tree_size(self.root / str(org)) + len(image) > limit:
                return False
            _write_once(path, image)
            return True

        return await to_thread.run_sync(write)

    async def available(self, org, panel, digests):
        return await to_thread.run_sync(
            lambda: all(self.path(org, panel, digest).is_file() for digest in digests)
        )
