"""Private Blob Storage persistence for the pipeline's raw and curated layers.

DuckDB and local files remain the working copy. Azure is authoritative for
previously uploaded raw files. Only an explicit seed run imports local history
that does not yet exist in Azure.
"""
import re
from pathlib import Path
from urllib.parse import urlsplit

from src import settings
from src.monitoring.logger import get_logger

log = get_logger("storage.azure")
SNAPSHOT = re.compile(r"leaderboard_\d{4}-\d{2}-\d{2}\.json")
API_PREFIX = "raw/tetrio/"
KAGGLE_PREFIX = "raw/tl_data/"
CURATED_FILES = ("player_snapshots.parquet", "players.parquet",
                 "player_progression.parquet")


class AzureStorage:
    def __init__(self, container):
        self.container = container
        self.raw_names = set()

    @classmethod
    def from_settings(cls):
        url = settings.AZURE_STORAGE_ACCOUNT_URL
        parsed = urlsplit(url)
        if (parsed.scheme != "https"
                or not re.fullmatch(r"[a-z0-9]{3,24}\.blob\.core\.windows\.net",
                                    parsed.netloc)
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise ValueError("AZURE_STORAGE_ACCOUNT_URL must be an HTTPS Azure Blob "
                             "account endpoint without credentials or a path")
        if not settings.AZURE_STORAGE_CONTAINER:
            raise ValueError("AZURE_STORAGE_CONTAINER is required for Azure storage")

        # Lazy import: the default local pipeline does not require Azure packages
        # or attempt to authenticate.
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import BlobServiceClient

        service = BlobServiceClient(url, credential=DefaultAzureCredential())
        return cls(service.get_container_client(settings.AZURE_STORAGE_CONTAINER))

    def _raw_path(self, name):
        if name == KAGGLE_PREFIX + settings.KAGGLE_FILE:
            return settings.RAW_KAGGLE_DIR / settings.KAGGLE_FILE
        if name.startswith(API_PREFIX):
            filename = name[len(API_PREFIX):]
            if SNAPSHOT.fullmatch(filename):
                return settings.RAW_API_DIR / filename
        return None

    def _local_raw(self):
        files = {}
        for path in settings.RAW_API_DIR.glob("leaderboard_*.json"):
            if not SNAPSHOT.fullmatch(path.name):
                raise ValueError(f"Unexpected raw snapshot filename: {path.name}")
            if path.is_file():
                files[API_PREFIX + path.name] = path
        baseline = settings.RAW_KAGGLE_DIR / settings.KAGGLE_FILE
        if baseline.is_file():
            files[KAGGLE_PREFIX + baseline.name] = baseline
        return files

    def _upload(self, name, path, *, overwrite):
        with path.open("rb") as stream:
            self.container.upload_blob(name, stream, overwrite=overwrite)
        log.info("Azure upload: %s (%d bytes)", name, path.stat().st_size)

    def _download(self, name, path):
        # A failed transfer cannot replace a valid local snapshot.
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".azure.tmp")
        try:
            with tmp.open("wb") as stream:
                self.container.download_blob(name).readinto(stream)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
        log.info("Azure restore: %s", name)

    def restore_raw(self, *, seed_local_history=False):
        """Restore all supported raw blobs; import local-only files on request."""
        remote = {}
        for item in self.container.list_blobs(name_starts_with="raw/"):
            path = self._raw_path(item.name)
            if path is not None:
                remote[item.name] = path
            else:
                # A new raw layout must be supported by integration before we
                # can process its history; do not silently omit historical data.
                raise ValueError(f"Unsupported raw blob: {item.name}")
        local = self._local_raw()
        missing = local.keys() - remote.keys()
        if missing and not seed_local_history:
            raise RuntimeError(
                f"{len(missing)} local-only raw files found. Review them and use "
                "--seed-local-history to import trusted history, or use a clean "
                "working copy. No files have been overwritten."
            )

        # Existing cloud paths win. No overwrite of a remote snapshot during
        # seeding (if another writer appears, let the SDK report the conflict).
        for name in sorted(missing):
            self._upload(name, local[name], overwrite=False)
        for name, path in sorted(remote.items()):
            self._download(name, path)
        self.raw_names = set(remote) | missing

    def persist_baseline(self, path: Path):
        name = KAGGLE_PREFIX + settings.KAGGLE_FILE
        if name not in self.raw_names:
            self._upload(name, path, overwrite=False)
            self.raw_names.add(name)

    def persist_snapshot(self, path: Path):
        if not SNAPSHOT.fullmatch(path.name):
            raise ValueError(f"Unexpected snapshot filename: {path.name}")
        name = API_PREFIX + path.name
        # One current file per UTC date, matching local overwrite semantics.
        self._upload(name, path, overwrite=True)
        self.raw_names.add(name)

    def publish_curated(self):
        # Check all three outputs exist before making any upload.
        paths = [settings.CURATED_DIR / filename for filename in CURATED_FILES]
        for path in paths:
            if not path.is_file():
                raise FileNotFoundError(path)
        for path in paths:
            self._upload("curated/" + path.name, path, overwrite=True)

    def publish_warehouse(self):
        """Keep a private DuckDB copy until the Azure SQL loader is available."""
        self._upload("warehouse/tetrio.duckdb", settings.WAREHOUSE_PATH,
                     overwrite=True)
