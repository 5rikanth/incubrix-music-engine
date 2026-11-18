"""Output storage adapters: S3-compatible (MinIO in docker compose) or local folder (tests/dev)."""
from __future__ import annotations

import os
from pathlib import Path


class LocalStorage:
    """Files on disk, served by the API at /files/<key> (dev and tests only)."""

    def __init__(self, root: str, public_base_url: str):
        self.root = Path(root)
        self.base = public_base_url.rstrip("/")

    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        p = self.root / key
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return key

    def get(self, key: str) -> bytes:
        return (self.root / key).read_bytes()

    def url(self, key: str) -> str:
        return f"{self.base}/files/{key}"

    def path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if not str(p).startswith(str(self.root.resolve())):
            raise FileNotFoundError(key)
        return p

    def ready(self) -> bool:
        self.root.mkdir(parents=True, exist_ok=True)
        return os.access(self.root, os.W_OK)


class S3Storage:
    def __init__(self, s):
        import boto3
        from botocore.config import Config
        cfg = Config(signature_version="s3v4", s3={"addressing_style": "path"})
        kw = dict(aws_access_key_id=s.s3_access_key, aws_secret_access_key=s.s3_secret_key,
                  region_name=s.s3_region, config=cfg)
        self.client = boto3.client("s3", endpoint_url=s.s3_endpoint_url, **kw)
        # links are signed against the public endpoint so they work outside the docker network
        self.public = boto3.client("s3", endpoint_url=s.s3_public_endpoint_url or s.s3_endpoint_url, **kw)
        self.bucket = s.s3_bucket
        self.expiry = s.link_expiry_s
        self._ensured = False

    def _ensure_bucket(self):
        if self._ensured:
            return
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except Exception:
            self.client.create_bucket(Bucket=self.bucket)
        self._ensured = True

    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        self._ensure_bucket()
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)
        return key

    def get(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def url(self, key: str) -> str:
        return self.public.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": key},
                                                  ExpiresIn=self.expiry)

    def ready(self) -> bool:
        try:
            self._ensure_bucket()
            return True
        except Exception:
            return False


def make_storage(settings):
    if settings.storage_backend == "local":
        return LocalStorage(settings.local_storage_dir, settings.public_base_url)
    return S3Storage(settings)
