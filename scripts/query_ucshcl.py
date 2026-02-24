#!/usr/bin/env python3
"""Build and submit Intersight HCL CompatibilityStatus requests for planned servers."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - validated at runtime
    yaml = None


DEFAULT_OS_VENDOR = "VMware"
DEFAULT_OS_VERSION = "ESXi 7.0 U3"
DEFAULT_VERSION_TYPE = "IMM"
DEFAULT_REQUEST_TYPE = "GetRecommendedDrivers"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Query Intersight HCL compatibility via isctl.")
    parser.add_argument(
        "--infra-mgmt-tools-access",
        required=True,
        help="Path to YAML/JSON infra_mgmt_tools_access file (used for intersight.isctl_config)",
    )
    parser.add_argument(
        "--raw-inventory-dir",
        required=True,
        help="Path to inventory/raw directory containing isctl collection JSON files",
    )
    parser.add_argument(
        "--output-json",
        required=True,
        help="Path to write raw CompatibilityStatus API response JSON",
    )
    parser.add_argument(
        "--payload-json",
        required=True,
        help="Path to write generated CompatibilityStatus request body JSON",
    )
    parser.add_argument(
        "--dataset-json",
        required=True,
        help="Path to write normalized HCL dataset used by LLD firmware validation",
    )
    parser.add_argument(
        "--stdout-log",
        default="",
        help="Optional path to write full raw stdout from isctl compatibility query",
    )
    parser.add_argument(
        "--stderr-log",
        default="",
        help="Optional path to write full raw stderr from isctl compatibility query",
    )
    parser.add_argument(
        "--query-log-json",
        default="",
        help="Optional path to write query execution metadata JSON",
    )
    parser.add_argument(
        "--os-vendor",
        default="",
        help="Optional override for ProfileList[].OsVendor (default: inferred from inventory)",
    )
    parser.add_argument(
        "--os-version",
        default="",
        help="Optional override for ProfileList[].OsVersion (default: inferred from inventory)",
    )
    parser.add_argument(
        "--version-type",
        default="",
        help="Optional override for ProfileList[].VersionType (default: inferred from inventory)",
    )
    parser.add_argument("--request-type", default=DEFAULT_REQUEST_TYPE, help="RequestType value")
    parser.add_argument("--personality", default="", help="ProfileList[].Personality")
    parser.add_argument(
        "--query-ids",
        default="",
        help="Optional comma-separated query IDs for server profile extraction (default: auto-detect from raw inventory)",
    )
    parser.add_argument("--timeout-seconds", type=int, default=180, help="Timeout for isctl create command")
    return parser.parse_args()


def ensure_yaml_available() -> None:
    if yaml is None:
        raise RuntimeError("PyYAML is required. Install with: python3 -m pip install pyyaml")


def load_structured_file(path: Path) -> Any:
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")

    suffix = path.suffix.lower()
    if suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    if suffix in {".yaml", ".yml"}:
        ensure_yaml_available()
        return yaml.safe_load(path.read_text(encoding="utf-8"))

    raise ValueError(f"Unsupported structured file extension for {path}")


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def resolve_isctl_config_path(raw_value: str, infra_access_path: Path) -> Path:
    value = os.path.expandvars(raw_value.strip())
    if not value:
        raise ValueError("infra_mgmt_tools_access.intersight.isctl_config is required")

    candidate = Path(value).expanduser()
    search_paths: list[Path] = []
    if candidate.is_absolute():
        search_paths.append(candidate)
    else:
        # Prefer paths relative to the infra access file for deterministic behavior.
        search_paths.append(infra_access_path.parent / candidate)
        # Keep current working directory as fallback for backward compatibility.
        search_paths.append(Path.cwd() / candidate)

    checked: list[str] = []
    for path in search_paths:
        resolved = path.resolve()
        checked.append(str(resolved))
        if resolved.exists() and resolved.is_file():
            return resolved

    raise FileNotFoundError(
        "Unable to resolve intersight.isctl_config. "
        f"Value='{raw_value}'. Checked: {', '.join(checked)}"
    )


def extract_records(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]

    if isinstance(payload, dict):
        if isinstance(payload.get("Results"), list):
            return [item for item in payload["Results"] if isinstance(item, dict)]
        if isinstance(payload.get("items"), list):
            return [item for item in payload["items"] if isinstance(item, dict)]
        return [payload]

    return []


def flatten_leaf_values(value: Any, prefix: str = "") -> list[tuple[str, str]]:
    leaves: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            key_str = f"{prefix}.{key}" if prefix else str(key)
            leaves.extend(flatten_leaf_values(item, key_str))
        return leaves
    if isinstance(value, list):
        for index, item in enumerate(value):
            key_str = f"{prefix}[{index}]"
            leaves.extend(flatten_leaf_values(item, key_str))
        return leaves
    if value is None:
        return leaves
    text = str(value).strip()
    if text:
        leaves.append((prefix, text))
    return leaves


def first_matching_value(record: dict[str, Any], candidate_keys: tuple[str, ...]) -> str:
    for key in candidate_keys:
        value = record.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return str(value).strip()
    return ""


def dedupe_keep_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        key = item.strip()
        if not key:
            continue
        lowered = key.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        result.append(key)
    return result


def load_raw_inventory_records(raw_inventory_dir: Path) -> dict[str, list[dict[str, Any]]]:
    records_by_query: dict[str, list[dict[str, Any]]] = {}
    for json_path in sorted(raw_inventory_dir.glob("*.json")):
        query_id = json_path.stem
        try:
            payload = load_structured_file(json_path)
        except Exception:
            continue
        records = extract_records(payload)
        if records:
            records_by_query[query_id] = records
    return records_by_query


def select_server_query_ids(records_by_query: dict[str, list[dict[str, Any]]], requested: list[str]) -> list[str]:
    if requested:
        selected = [query_id for query_id in requested if query_id in records_by_query]
        if selected:
            return dedupe_keep_order(selected)

    auto = [
        query_id
        for query_id in records_by_query.keys()
        if any(token in query_id.lower() for token in ("compute", "blade", "rack", "server"))
    ]
    if auto:
        return dedupe_keep_order(auto)
    return sorted(records_by_query.keys())


def canonical_os_vendor(value: str) -> str:
    lowered = value.lower()
    mapping = (
        ("vmware", "VMware"),
        ("esxi", "VMware"),
        ("red hat", "Red Hat"),
        ("rhel", "Red Hat"),
        ("suse", "SUSE"),
        ("ubuntu", "Ubuntu"),
        ("windows", "Windows"),
        ("centos", "CentOS"),
    )
    for needle, vendor in mapping:
        if needle in lowered:
            return vendor
    return ""


def infer_os_version_from_text(value: str) -> str:
    text = value.strip()
    if not text:
        return ""
    esxi_match = re.search(r"\bESXi\s+\d+(?:\.\d+)?(?:\s*U\d+)?\b", text, flags=re.I)
    if esxi_match:
        version = esxi_match.group(0)
        return "ESXi " + version.split(None, 1)[1] if " " in version else version

    generic_match = re.search(
        r"\b(?:Windows|Ubuntu|RHEL|Red Hat|SUSE)\s+[A-Za-z0-9_.()\- ]{1,20}\b",
        text,
        flags=re.I,
    )
    if generic_match:
        return " ".join(generic_match.group(0).split())
    return ""


def collect_global_hcl_hints(records_by_query: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    os_vendors: list[str] = []
    os_versions: list[str] = []
    version_types: list[str] = []
    personalities: list[str] = []
    adapter_models: list[str] = []
    firmware_versions: list[str] = []
    ucs_versions: list[str] = []

    for records in records_by_query.values():
        for record in records:
            if not isinstance(record, dict):
                continue
            leaf_values = flatten_leaf_values(record)

            for key, value in leaf_values:
                lower_key = key.lower()
                vendor = canonical_os_vendor(value)
                if vendor:
                    os_vendors.append(vendor)

                os_version = infer_os_version_from_text(value)
                if os_version:
                    os_versions.append(os_version)

                if "versiontype" in lower_key or "version_type" in lower_key:
                    version_types.append(value)
                elif value.upper() in {"UCSM", "IMM", "INTERSIGHT"}:
                    version_types.append(value.upper())

                if "personality" in lower_key:
                    personalities.append(value)

                if any(token in lower_key for token in ("adapter", "vic", "nic", "hba")) and "model" in lower_key:
                    adapter_models.append(value)
                if any(token in lower_key for token in ("adapter", "vic", "nic", "hba")) and any(
                    token in lower_key for token in ("firmware", "version")
                ):
                    firmware_versions.append(value)

                if re.search(r"\d+\.\d+\(\d+(?:\.\d+)?\)", value):
                    if any(token in lower_key for token in ("ucs", "firmware", "version")):
                        ucs_versions.append(value)
                        firmware_versions.append(value)

                if "ucsx-v" in value.lower() or "vic" in value.lower():
                    adapter_models.append(value)

    return {
        "os_vendor": dedupe_keep_order(os_vendors)[0] if os_vendors else "",
        "os_version": dedupe_keep_order(os_versions)[0] if os_versions else "",
        "version_type": dedupe_keep_order(version_types)[0] if version_types else "",
        "personality": dedupe_keep_order(personalities)[0] if personalities else "",
        "adapter_models": dedupe_keep_order(adapter_models)[:6],
        "firmware_versions": dedupe_keep_order(firmware_versions)[:8],
        "ucs_versions": dedupe_keep_order(ucs_versions)[:8],
    }


def infer_os_vendor(
    record: dict[str, Any],
    leaf_values: list[tuple[str, str]],
    global_hints: dict[str, Any],
    override: str,
) -> str:
    if override.strip():
        return override.strip()

    explicit = first_matching_value(record, ("OsVendor", "OSVendor", "OperatingSystemVendor", "Vendor"))
    vendor = canonical_os_vendor(explicit) if explicit else ""
    if vendor:
        return vendor

    for _, value in leaf_values:
        vendor = canonical_os_vendor(value)
        if vendor:
            return vendor

    global_vendor = str(global_hints.get("os_vendor", "")).strip()
    if global_vendor:
        return global_vendor
    return DEFAULT_OS_VENDOR


def infer_os_version(
    record: dict[str, Any],
    leaf_values: list[tuple[str, str]],
    global_hints: dict[str, Any],
    override: str,
) -> str:
    if override.strip():
        return override.strip()

    explicit = first_matching_value(record, ("OsVersion", "OSVersion", "OperatingSystemVersion"))
    version = infer_os_version_from_text(explicit) if explicit else ""
    if version:
        return version

    for _, value in leaf_values:
        version = infer_os_version_from_text(value)
        if version:
            return version

    global_version = str(global_hints.get("os_version", "")).strip()
    if global_version:
        return global_version
    return DEFAULT_OS_VERSION


def infer_version_type(
    record: dict[str, Any],
    leaf_values: list[tuple[str, str]],
    global_hints: dict[str, Any],
    override: str,
) -> str:
    def canonical(value: str) -> str:
        token = value.strip().upper()
        if token in {"INTERSIGHT", "IMM"}:
            return "IMM"
        if token in {"UCSM", "IMC"}:
            return token
        return ""

    if override.strip():
        mapped = canonical(override)
        return mapped or DEFAULT_VERSION_TYPE

    explicit = first_matching_value(record, ("VersionType", "versionType"))
    if explicit:
        mapped = canonical(explicit)
        if mapped:
            return mapped

    for key, value in leaf_values:
        lower_key = key.lower()
        if "versiontype" in lower_key or "version_type" in lower_key:
            mapped = canonical(value)
            if mapped:
                return mapped
        if value.upper() in {"UCSM", "IMM", "INTERSIGHT"}:
            mapped = canonical(value)
            if mapped:
                return mapped

    global_type = str(global_hints.get("version_type", "")).strip()
    if global_type:
        mapped = canonical(global_type)
        if mapped:
            return mapped
    return DEFAULT_VERSION_TYPE


def build_products(
    leaf_values: list[tuple[str, str]],
    fallback_model: str,
    fallback_firmware: str,
    global_models: list[str],
    global_firmwares: list[str],
) -> list[dict[str, Any]]:
    model_candidates: list[str] = []
    firmware_candidates: list[str] = []

    for key, value in leaf_values:
        lower_key = key.lower()
        lower_value = value.lower()
        if any(token in lower_key for token in ("adapter", "vic", "nic", "hba")) and "model" in lower_key:
            model_candidates.append(value)
        if any(token in lower_key for token in ("adapter", "vic", "nic", "hba")) and "firmware" in lower_key:
            firmware_candidates.append(value)
        if re.search(r"\d+\.\d+\(\d+\.\d+\)", value) or re.search(r"\d+\.\d+\(\d+\)", value):
            if any(token in lower_key for token in ("firmware", "version")):
                firmware_candidates.append(value)
        if "ucsx-v" in lower_value or "vic" in lower_value:
            model_candidates.append(value)

    models = dedupe_keep_order(model_candidates)[:4]
    firmwares = dedupe_keep_order(firmware_candidates)[:4]

    if not models:
        models = dedupe_keep_order(global_models)[:4] if global_models else []
    if not models:
        models = [fallback_model]
    if not firmwares:
        firmwares = dedupe_keep_order(global_firmwares)[:4] if global_firmwares else []
    if not firmwares:
        firmwares = [fallback_firmware] if fallback_firmware else ["Unknown"]

    return [
        {
            "Model": model,
            "Firmwares": [{"FirmwareVersion": firmware} for firmware in firmwares],
        }
        for model in models
    ]


def infer_ucs_version(record: dict[str, Any], leaf_values: list[tuple[str, str]], global_versions: list[str]) -> str:
    explicit = first_matching_value(
        record,
        (
            "UcsVersion",
            "UCSVersion",
            "RunningFirmware",
            "FirmwareVersion",
            "Version",
        ),
    )
    if explicit:
        return explicit

    for _, value in leaf_values:
        if re.search(r"\d+\.\d+\(\d+(?:\.\d+)?\)", value):
            return value
    if global_versions:
        return global_versions[0]
    return "Unknown"


def infer_processor_model(record: dict[str, Any], leaf_values: list[tuple[str, str]]) -> str:
    explicit = first_matching_value(
        record,
        (
            "ProcessorModel",
            "CpuModel",
            "CPUModel",
            "ProcessorType",
        ),
    )
    if explicit:
        return explicit

    for _, value in leaf_values:
        if "xeon" in value.lower() or "epyc" in value.lower():
            return value
    return "Unknown"


def infer_server_model(record: dict[str, Any], leaf_values: list[tuple[str, str]]) -> str:
    explicit = first_matching_value(
        record,
        (
            "ServerModel",
            "Model",
            "PlatformType",
        ),
    )
    if explicit:
        return explicit

    for _, value in leaf_values:
        if value.upper().startswith(("UCS", "HX", "C22", "C24", "B", "X")) and "-" in value:
            return value
    return "Unknown"


def infer_server_key(record: dict[str, Any]) -> str:
    for key in ("Serial", "Moid", "Name", "Dn"):
        value = record.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return str(value).strip()
    return ""


def is_wrapper_status_record(record: dict[str, Any]) -> bool:
    if "query_id" not in record and "status" not in record:
        return False
    keys = set(record.keys())
    wrapper_keys = {"query_id", "status", "note", "exit_code", "stderr_file", "raw_text"}
    return keys.issubset(wrapper_keys)


def build_profiles_from_raw_inventory(
    records_by_query: dict[str, list[dict[str, Any]]],
    query_ids: list[str],
    os_vendor_override: str,
    os_version_override: str,
    version_type_override: str,
    personality_override: str,
) -> list[dict[str, Any]]:
    profiles: list[dict[str, Any]] = []
    seen_servers: set[str] = set()
    global_hints = collect_global_hcl_hints(records_by_query)
    selected_query_ids = select_server_query_ids(records_by_query, query_ids)

    for query_id in selected_query_ids:
        for record in records_by_query.get(query_id, []):
            if not isinstance(record, dict):
                continue
            if is_wrapper_status_record(record):
                continue
            leaf_values = flatten_leaf_values(record)
            server_key = infer_server_key(record) or "|".join(
                [
                    infer_server_model(record, leaf_values),
                    infer_processor_model(record, leaf_values),
                    infer_ucs_version(record, leaf_values, global_hints.get("ucs_versions", [])),
                ]
            )
            if server_key.lower() in seen_servers:
                continue
            seen_servers.add(server_key.lower())

            server_model = infer_server_model(record, leaf_values)
            processor_model = infer_processor_model(record, leaf_values)
            ucs_version = infer_ucs_version(record, leaf_values, global_hints.get("ucs_versions", []))
            # Keep HCL payload minimal and schema-safe for FillSupportedVersions requests.
            products: list[dict[str, Any]] = []
            os_vendor = infer_os_vendor(record, leaf_values, global_hints, os_vendor_override)
            os_version = infer_os_version(record, leaf_values, global_hints, os_version_override)
            version_type = infer_version_type(record, leaf_values, global_hints, version_type_override)
            personality = personality_override.strip() or str(global_hints.get("personality", "")).strip()

            profiles.append(
                {
                    "OsVendor": os_vendor,
                    "OsVersion": os_version,
                    "ProcessorModel": processor_model,
                    "UcsVersion": ucs_version,
                    "VersionType": version_type,
                    "ServerModel": server_model,
                    "Products": products,
                    "Personality": personality,
                }
            )

    if not profiles:
        raise ValueError(
            "No server profiles were constructed from raw inventory. Ensure compute/server inventory queries returned records."
        )
    return profiles


def normalize_status_value(value: Any) -> str:
    text = str(value).strip().lower()
    if text in {"true", "yes", "supported", "pass", "ok", "compatible", "validated"}:
        return "Supported"
    if text in {"false", "no", "unsupported", "fail", "not supported", "incompatible"}:
        return "Not Supported"
    return "Unknown"


def normalize_hcl_dataset(response_payload: Any) -> list[dict[str, str]]:
    dataset: list[dict[str, str]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            model = (
                node.get("Model")
                or node.get("ServerModel")
                or node.get("ProductModel")
                or node.get("Component")
                or node.get("Name")
                or ""
            )
            version = (
                node.get("FirmwareVersion")
                or node.get("DriverVersion")
                or node.get("Version")
                or node.get("UcsVersion")
                or ""
            )
            status_raw = (
                node.get("Status")
                or node.get("Supported")
                or node.get("CompatibilityStatus")
                or node.get("ValidationStatus")
                or node.get("IsValidated")
                or node.get("IsCompatible")
                or ""
            )
            if str(model).strip() and str(version).strip():
                dataset.append(
                    {
                        "model": str(model).strip(),
                        "version": str(version).strip(),
                        "status": normalize_status_value(status_raw),
                    }
                )
            for value in node.values():
                walk(value)
            return

        if isinstance(node, list):
            for item in node:
                walk(item)

    walk(response_payload)
    if not dataset:
        return []
    deduped: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in dataset:
        key = f"{entry['model'].lower()}|{entry['version'].lower()}|{entry['status'].lower()}"
        if key in seen:
            continue
        seen.add(key)
        deduped.append(entry)
    return deduped


def run_hcl_compatibility_query(
    payload: dict[str, Any],
    isctl_config: Path,
    timeout_seconds: int,
) -> tuple[dict[str, Any], str, str, list[str]]:
    command = ["isctl", "create", "hcl", "compatibilitystatus", "--bodyformat", "json", "--output", "json"]
    env = os.environ.copy()
    env["ISCONFIG"] = str(isctl_config)

    result = subprocess.run(
        command,
        input=json.dumps(payload, ensure_ascii=False),
        text=True,
        capture_output=True,
        timeout=timeout_seconds,
        env=env,
    )
    stdout = result.stdout
    stderr = result.stderr
    if result.returncode != 0:
        raise RuntimeError(
            f"isctl compatibilitystatus query failed with rc={result.returncode}: {stderr.strip()}"
        )

    stdout_stripped = stdout.strip()
    if not stdout_stripped:
        raise RuntimeError("isctl compatibilitystatus query returned empty stdout")

    # isctl can prepend an informational line before JSON payload.
    if not stdout_stripped.startswith("{") and not stdout_stripped.startswith("["):
        for marker in ("{", "["):
            idx = stdout_stripped.find(marker)
            if idx != -1:
                stdout_stripped = stdout_stripped[idx:]
                break

    try:
        parsed = json.loads(stdout_stripped)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Failed to parse compatibilitystatus response as JSON: {exc}") from exc

    if isinstance(parsed, dict):
        return parsed, stdout, stderr, command
    return {"raw_response": parsed}, stdout, stderr, command


def main() -> int:
    args = parse_args()
    infra_access_path = Path(args.infra_mgmt_tools_access).expanduser().resolve()
    raw_inventory_dir = Path(args.raw_inventory_dir).expanduser().resolve()
    output_json = Path(args.output_json).expanduser().resolve()
    payload_json = Path(args.payload_json).expanduser().resolve()
    dataset_json = Path(args.dataset_json).expanduser().resolve()
    stdout_log = (
        Path(args.stdout_log).expanduser().resolve()
        if args.stdout_log
        else output_json.with_suffix(".stdout.log")
    )
    stderr_log = (
        Path(args.stderr_log).expanduser().resolve()
        if args.stderr_log
        else output_json.with_suffix(".stderr.log")
    )
    query_log_json = (
        Path(args.query_log_json).expanduser().resolve()
        if args.query_log_json
        else output_json.with_name(f"{output_json.stem}.query.json")
    )

    try:
        infra_access = load_structured_file(infra_access_path)
        if not isinstance(infra_access, dict):
            raise ValueError("infra_mgmt_tools_access must be a YAML/JSON object")

        intersight = infra_access.get("intersight", {})
        if not isinstance(intersight, dict):
            raise ValueError("infra_mgmt_tools_access must include object key 'intersight'")
        raw_isctl_config = str(intersight.get("isctl_config", "")).strip()
        isctl_config_path = resolve_isctl_config_path(raw_isctl_config, infra_access_path)

        raw_records_by_query = load_raw_inventory_records(raw_inventory_dir)
        if not raw_records_by_query:
            raise ValueError(f"No readable raw inventory JSON files found in {raw_inventory_dir}")

        query_ids = [item.strip() for item in args.query_ids.split(",") if item.strip()]
        selected_query_ids = select_server_query_ids(raw_records_by_query, query_ids)
        profiles = build_profiles_from_raw_inventory(
            records_by_query=raw_records_by_query,
            query_ids=query_ids,
            os_vendor_override=args.os_vendor,
            os_version_override=args.os_version,
            version_type_override=args.version_type,
            personality_override=args.personality,
        )
        payload = {"ProfileList": profiles, "RequestType": args.request_type}
        write_json(payload_json, payload)

        response_payload, raw_stdout, raw_stderr, command = run_hcl_compatibility_query(
            payload=payload,
            isctl_config=isctl_config_path,
            timeout_seconds=args.timeout_seconds,
        )
        write_json(output_json, response_payload)
        write_text(stdout_log, raw_stdout)
        write_text(stderr_log, raw_stderr)

        dataset = normalize_hcl_dataset(response_payload)
        write_json(dataset_json, dataset)
        write_json(
            query_log_json,
            {
                "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                "command": command,
                "isconfig_set": True,
                "isconfig_path": str(isctl_config_path),
                "payload_json": str(payload_json),
                "response_json": str(output_json),
                "dataset_json": str(dataset_json),
                "stdout_log": str(stdout_log),
                "stderr_log": str(stderr_log),
                "profile_count": len(profiles),
                "dataset_count": len(dataset),
                "server_query_ids_used": selected_query_ids,
            },
        )

        summary = {
            "status": "ok",
            "profile_count": len(profiles),
            "dataset_count": len(dataset),
            "payload_json": str(payload_json),
            "response_json": str(output_json),
            "dataset_json": str(dataset_json),
            "stdout_log": str(stdout_log),
            "stderr_log": str(stderr_log),
            "query_log_json": str(query_log_json),
            "server_query_ids_used": selected_query_ids,
        }
        print(json.dumps(summary))
        return 0
    except Exception as exc:
        error_text = str(exc)
        try:
            write_text(stderr_log, error_text + "\n")
            write_json(
                query_log_json,
                {
                    "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "status": "error",
                    "error": error_text,
                    "payload_json": str(payload_json),
                    "response_json": str(output_json),
                    "dataset_json": str(dataset_json),
                    "stdout_log": str(stdout_log),
                    "stderr_log": str(stderr_log),
                },
            )
        except Exception:
            pass
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
