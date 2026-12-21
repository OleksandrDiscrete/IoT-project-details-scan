import hashlib

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import settings


class S3StorageService:
    def __init__(self) -> None:
        self.bucket_name = settings.S3_BUCKET_NAME
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.S3_ENDPOINT_URL,
            aws_access_key_id=settings.S3_ACCESS_KEY,
            aws_secret_access_key=settings.S3_SECRET_KEY,
            region_name="us-east-1",
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
            ),
        )

    @staticmethod
    def compute_sha256(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def ensure_bucket_exists(self) -> None:
        try:
            self.client.head_bucket(Bucket=self.bucket_name)
        except ClientError as exc:
            error_code = exc.response.get("Error", {}).get("Code", "")
            if error_code in {"404", "NoSuchBucket", "NotFound"}:
                self.client.create_bucket(Bucket=self.bucket_name)
            else:
                raise

    def upload_bytes(self, s3_key: str, data: bytes, content_type: str) -> None:
        self.ensure_bucket_exists()
        self.client.put_object(
            Bucket=self.bucket_name,
            Key=s3_key,
            Body=data,
            ContentType=content_type,
        )

    def download_bytes(self, s3_key: str) -> bytes:
        response = self.client.get_object(Bucket=self.bucket_name, Key=s3_key)
        return response["Body"].read()


storage_service = S3StorageService()
