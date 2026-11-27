"""Read-only example tool. Compare supplied identifiers without accessing workspace data."""
import re
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

router = APIRouter()


class EvidenceCheck(BaseModel):
    sample_count: int
    matched_count: int
    missing: list[str]
    unexpected: list[str]
    repeated_samples: list[str]
    repeated_evidence: list[str]


def index_ids(text: str) -> tuple[dict[str, int], list[str]]:
    counts = {}
    for entry in re.split(r"[,，\r\n]", text):
        identifier = entry.strip()
        if identifier:
            counts[identifier] = counts.get(identifier, 0) + 1
    return counts, [key for key, count in counts.items() if count > 1]


@router.get("/example-tools/soc/evidence-check", response_model=EvidenceCheck,
            operation_id="check_soc_evidence", summary="核对样本证据",
            description="对照两列样本编号，返回去重覆盖数量、缺失、范围外和重复编号。")
def check_evidence(
    expected: Annotated[str, Query(min_length=1, max_length=2000, description="应核样本编号，以逗号分隔")],
    received: Annotated[str, Query(max_length=2000, description="已登记证据对应的样本编号，以逗号分隔；空字符串表示尚未收到证据")],
) -> EvidenceCheck:
    samples, repeated_samples = index_ids(expected)
    evidence, repeated_evidence = index_ids(received)
    if not samples:
        raise HTTPException(status_code=422, detail="请至少提供一个应核样本编号")
    missing = [key for key in samples if key not in evidence]
    return EvidenceCheck(
        sample_count=len(samples), matched_count=len(samples) - len(missing),
        missing=missing, unexpected=[key for key in evidence if key not in samples],
        repeated_samples=repeated_samples, repeated_evidence=repeated_evidence,
    )
