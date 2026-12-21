from datetime import datetime

from pydantic import BaseModel, ConfigDict


class EvidenceResponse(BaseModel):
    id: int
    client_uuid: str
    product_id: int
    protocol_id: int
    requirement_id: int
    replaces_evidence_id: int | None
    file_name: str
    mime_type: str
    file_size: int
    s3_key: str
    sha256_hash: str
    status: str
    uploaded_by_id: int
    uploaded_at: datetime

    model_config = ConfigDict(from_attributes=True)
