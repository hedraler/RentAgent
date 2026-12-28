"""The registered, integrated application requires the evidence-reference protocol."""

import os


def references_active() -> bool:
    mode = os.getenv("RENT_EVIDENCE_PROTOCOL")
    if mode not in (None, "references-v1"):
        raise ValueError("Unknown evidence protocol")
    return mode == "references-v1" or (
        os.getenv("RENT_SOURCE") == "enjoyrent" and bool(os.getenv("MS_NACOS_ADDRESS"))
    )
