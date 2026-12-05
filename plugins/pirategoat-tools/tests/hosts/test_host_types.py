"""Tests for host-context data types."""

import re
from pathlib import Path
from typing import get_args

from hosts.host_types import (
    Banner,
    BannerReason,
    HostEntry,
    HostContextManifest,
)


def test_manifest_serialization_roundtrip():
    unresolved = [{"name": "jetpack", "reason": "not_found"}]
    diagnostics = {"resolvers_consulted": ["wp-env"]}
    manifest = HostContextManifest(
        version=2,
        resolved=[HostEntry(
            name="wp", kind="runtime-host", path="/x", source="wp-env", version="6.9",
            version_freshness="2026-09-04T00:04:08Z", confidence="high", notes={"personal": False},
        )],
        unresolved=unresolved,
        banner=Banner(True, "partial_unresolved", "Jetpack was unavailable.", unresolved),
        diagnostics=diagnostics,
    )
    payload = {
        "version": 2,
        "resolved": [{
            "name": "wp", "kind": "runtime-host", "path": "/x", "source": "wp-env",
            "version": "6.9", "version_freshness": "2026-09-04T00:04:08Z",
            "confidence": "high", "notes": {"personal": False},
        }],
        "unresolved": [{"name": "jetpack", "reason": "not_found"}],
        "banner": {
            "degraded": True, "reason": "partial_unresolved", "message": "Jetpack was unavailable.",
            "unresolved": [{"name": "jetpack", "reason": "not_found"}],
        },
        "diagnostics": {"resolvers_consulted": ["wp-env"]},
    }

    assert manifest.to_dict() == payload
    assert HostContextManifest.from_dict(payload) == manifest


def test_typescript_banner_reasons_match_runtime_contract():
    """Runtime banner reasons and the public TypeScript type are one API."""
    schema = (
        Path(__file__).resolve().parents[2] / "schemas" / "review-output.ts"
    ).read_text()
    interface = re.search(
        r"export interface HostContextBanner\s*\{.*?\breason:\s*([^;]+);",
        schema,
        re.DOTALL,
    )
    assert interface is not None
    ts_reasons = set(re.findall(r'"([a-z_]+)"', interface.group(1)))

    assert ts_reasons == {"partial_unresolved", "fully_unavailable"}
    assert set(get_args(BannerReason)) == {"partial_unresolved", "fully_unavailable"}
