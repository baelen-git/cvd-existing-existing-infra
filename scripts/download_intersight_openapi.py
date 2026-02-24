#!/usr/bin/env python3
"""Resolve and download Intersight OpenAPI JSON from the downloads page."""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


DEFAULT_DOWNLOADS_URL = "https://intersight.com/apidocs/downloads/"
DEFAULT_REFERENCE_LABEL = "Intersight OpenAPI JSON format"
DEFAULT_REFERENCE_KEY = "apidocs.downloads.openApiV3SpecJSON"
USER_AGENT = "codex-cvd-lld/1.0"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Download Intersight OpenAPI JSON via downloads page resolution.")
    parser.add_argument("--downloads-url", default=DEFAULT_DOWNLOADS_URL, help="Intersight downloads page URL")
    parser.add_argument(
        "--reference-label",
        default=DEFAULT_REFERENCE_LABEL,
        help="Reference label to match for the OpenAPI JSON entry",
    )
    parser.add_argument(
        "--reference-key",
        default=DEFAULT_REFERENCE_KEY,
        help="Expected i18n key in the downloads frontend bundle",
    )
    parser.add_argument("--output-json", required=True, help="Path to write resolved OpenAPI JSON")
    parser.add_argument("--metadata-json", required=True, help="Path to write resolution metadata JSON")
    parser.add_argument("--timeout-seconds", type=int, default=60, help="HTTP timeout in seconds")
    return parser.parse_args()


def fetch_text_url(url: str, timeout: int) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="ignore")


def fetch_json_url(url: str, timeout: int) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read().decode("utf-8")
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError(f"Downloaded JSON is not an object: {url}")
    return data


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def find_anchor_href_by_text(html_text: str, base_url: str, target_text: str) -> str:
    anchor_pattern = re.compile(
        r"<a\b[^>]*href=['\"](?P<href>[^'\"]+)['\"][^>]*>(?P<text>.*?)</a>",
        flags=re.I | re.S,
    )
    for match in anchor_pattern.finditer(html_text):
        anchor_text = re.sub(r"<[^>]+>", " ", match.group("text"))
        anchor_text = " ".join(anchor_text.split())
        if target_text.lower() in anchor_text.lower():
            return urllib.parse.urljoin(base_url, match.group("href").strip())
    return ""


def extract_data_value_by_id(html_text: str, element_id: str) -> str:
    pattern = re.compile(
        rf"<[^>]*\bid=['\"]{re.escape(element_id)}['\"][^>]*\bdata-value=['\"]([^'\"]+)['\"]",
        flags=re.I,
    )
    match = pattern.search(html_text)
    if match:
        return match.group(1).strip()

    reverse_pattern = re.compile(
        rf"<[^>]*\bdata-value=['\"]([^'\"]+)['\"][^>]*\bid=['\"]{re.escape(element_id)}['\"]",
        flags=re.I,
    )
    reverse_match = reverse_pattern.search(html_text)
    return reverse_match.group(1).strip() if reverse_match else ""


def resolve_openapi_json_url(downloads_html: str, downloads_url: str, reference_label: str) -> tuple[str, str]:
    direct_href = find_anchor_href_by_text(downloads_html, downloads_url, reference_label)
    if direct_href and direct_href.lower().endswith(".json"):
        return direct_href, "direct_anchor"

    base_an_apidocs = extract_data_value_by_id(downloads_html, "baseAnApidocsUrl")
    if not base_an_apidocs:
        raise ValueError("Unable to resolve baseAnApidocsUrl from downloads page")

    build_version = base_an_apidocs.rstrip("/").split("/")[-1]
    if not build_version:
        raise ValueError("Unable to resolve an-apidocs build version from downloads page")

    spec_url = urllib.parse.urljoin(
        base_an_apidocs if base_an_apidocs.endswith("/") else base_an_apidocs + "/",
        f"model/intersight-openapi-v3-{build_version}.json",
    )
    return spec_url, "derived_from_baseAnApidocsUrl"


def resolve_bundle_url(downloads_html: str) -> str:
    base_ucs_apidocs = extract_data_value_by_id(downloads_html, "baseUrl")
    if not base_ucs_apidocs:
        raise ValueError("Unable to resolve baseUrl from downloads page")
    return urllib.parse.urljoin(
        base_ucs_apidocs if base_ucs_apidocs.endswith("/") else base_ucs_apidocs + "/",
        "build/base-bundle.js",
    )


def main() -> int:
    args = parse_args()
    output_json = Path(args.output_json).expanduser().resolve()
    metadata_json = Path(args.metadata_json).expanduser().resolve()

    try:
        downloads_html = fetch_text_url(args.downloads_url, timeout=args.timeout_seconds)
        bundle_url = resolve_bundle_url(downloads_html)
        bundle_text = fetch_text_url(bundle_url, timeout=args.timeout_seconds)
        if args.reference_key not in bundle_text:
            raise ValueError(f"Downloads bundle missing expected reference key '{args.reference_key}'")

        spec_url, resolver = resolve_openapi_json_url(
            downloads_html=downloads_html,
            downloads_url=args.downloads_url,
            reference_label=args.reference_label,
        )
        spec_data = fetch_json_url(spec_url, timeout=args.timeout_seconds)

        metadata = {
            "source": "downloads_page",
            "downloads_url": args.downloads_url,
            "downloads_bundle_url": bundle_url,
            "reference_key": args.reference_key,
            "reference_label": args.reference_label,
            "resolver": resolver,
            "url": spec_url,
            "version": spec_data.get("info", {}).get("version", "unknown"),
        }
        write_json(output_json, spec_data)
        write_json(metadata_json, metadata)
        print(json.dumps(metadata))
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
