"""Check S3 manifest bindings in QuickSight JSON asset bundles."""

import argparse
import json
import sys
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile


def object_value(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON field {key!r}")
        obj[key] = value
    return obj


def load_bundle(path):
    assets = {"dashboard": {}, "dataset": {}, "datasource": {}}
    id_fields = {"dashboard": "dashboardId", "dataset": "dataSetId", "datasource": "dataSourceId"}
    with ZipFile(path) as archive:
        for member in archive.infolist():
            entry = PurePosixPath(member.filename)
            if len(entry.parts) != 2 or entry.suffix != ".json":
                continue
            kind, _ = entry.parts
            if kind not in assets:
                continue
            if entry.stem in assets[kind]:
                raise ValueError(f"duplicate {kind} ID {entry.stem!r}")
            with archive.open(member) as content:
                asset = object_value(json.load(content, object_pairs_hook=unique_fields), member.filename)
            if asset.get(id_fields[kind], entry.stem) != entry.stem:
                raise ValueError(f"{member.filename} has a conflicting resource ID")
            assets[kind][entry.stem] = asset
    if not assets["dashboard"]:
        raise ValueError("bundle contains no dashboard definitions")
    return assets


def load_overrides(path, source_ids):
    if path is None:
        return {}
    with path.open(encoding="utf-8-sig") as content:
        payload = object_value(json.load(content, object_pairs_hook=unique_fields), "override file")
    config = object_value(payload.get("ResourceIdOverrideConfiguration", {}), "resource ID overrides")
    prefix = config.get("PrefixForAllResources", "")
    if not isinstance(prefix, str):
        raise ValueError("PrefixForAllResources must be a string")
    aliases = {prefix + source_id: source_id for source_id in source_ids}
    entries = payload.get("DataSources", [])
    if not isinstance(entries, list):
        raise ValueError("DataSources must be a JSON array")
    overrides = {}
    for entry in entries:
        entry = object_value(entry, "data source override")
        override_id = entry.get("DataSourceId")
        if not isinstance(override_id, str):
            raise ValueError("data source override requires a string DataSourceId")
        if override_id not in aliases:
            raise ValueError(f"override references unknown data source {override_id!r}")
        source_id = aliases[override_id]
        if source_id in overrides:
            raise ValueError(f"duplicate override for data source {override_id!r}")
        overrides[source_id] = object_value(
            entry.get("DataSourceParameters", {}), f"parameters for {override_id!r}"
        )
    return overrides


def references(node, field):
    """Collect references from nested dashboard and dataset definitions."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == field:
                if not isinstance(value, str):
                    raise ValueError(f"{field} must be a QuickSight ARN")
                yield value
            else:
                yield from references(value, field)
    elif isinstance(node, list):
        for item in node:
            yield from references(item, field)


def manifest_location(source, params):
    if params:
        if set(params) != {"S3Parameters"}:
            raise ValueError("S3 data source override must use S3Parameters")
        s3 = object_value(params["S3Parameters"], "S3Parameters")
        location = object_value(s3.get("ManifestFileLocation"), "ManifestFileLocation")
        bucket, key = location.get("Bucket"), location.get("Key")
    else:
        config = object_value(source.get("dataSourceParameters"), "dataSourceParameters")
        s3 = object_value(config.get("s3Parameters"), "s3Parameters")
        location = object_value(s3.get("manifestFileLocation"), "manifestFileLocation")
        bucket, key = location.get("bucket"), location.get("key")
    if not isinstance(bucket, str) or not isinstance(key, str) or not bucket or not key:
        raise ValueError("manifest location requires a bucket and key")
    return f"s3://{bucket}/{key}"


def check_bundle(assets, overrides, allowlist):
    checked = 0
    findings = []
    resource_arns = {}

    def resource_ids(asset, field, kind):
        ids = set()
        for arn in references(asset, field):
            parts = arn.split(":", 5)
            if len(parts) != 6 or parts[0] != "arn" or parts[2] != "quicksight":
                raise ValueError(f"{field} must be a QuickSight {kind} ARN")
            resource_kind, _, resource_id = parts[5].partition("/")
            if resource_kind != kind or not resource_id or "/" in resource_id:
                raise ValueError(f"{field} must be a QuickSight {kind} ARN")
            previous = resource_arns.setdefault((kind, resource_id), arn)
            if previous != arn:
                raise ValueError(f"conflicting ARNs for {kind} {resource_id!r}")
            ids.add(resource_id)
        return sorted(ids)

    def check_dataset(dataset_id, path, ancestors):
        nonlocal checked
        dataset = assets["dataset"].get(dataset_id)
        path = f"{path} -> dataset {dataset_id}"
        if dataset is None or dataset_id in ancestors:
            reason = "missing from bundle" if dataset is None else "cyclic dataset reference"
            findings.append(f"{path}: {reason}")
            return
        for source_id in resource_ids(dataset, "dataSourceArn", "datasource"):
            source = assets["datasource"].get(source_id)
            source_path = f"{path} -> data source {source_id}"
            if source is None:
                findings.append(f"{source_path}: missing from bundle")
            elif source.get("type") == "S3":
                try:
                    actual = manifest_location(source, overrides.get(source_id, {}))
                except ValueError as exc:
                    findings.append(f"{source_path}: {exc}")
                    continue
                checked += 1
                if actual not in allowlist:
                    findings.append(f"{source_path}: unexpected manifest {actual}")
            elif not source.get("type"):
                findings.append(f"{source_path}: missing data source type")
        for parent_id in resource_ids(dataset, "dataSetArn", "dataset"):
            check_dataset(parent_id, path, ancestors | {dataset_id})

    for dashboard_id, dashboard in sorted(assets["dashboard"].items()):
        for dataset_id in resource_ids(dashboard, "dataSetArn", "dataset"):
            check_dataset(dataset_id, f"dashboard {dashboard_id}", set())
    if not checked and not findings:
        findings.append("no dashboard S3 manifest bindings found")
    return checked, findings


def allowed_manifest(value):
    bucket, _, key = value.removeprefix("s3://").partition("/")
    if not value.startswith("s3://") or not bucket or not key:
        raise argparse.ArgumentTypeError("expected s3://bucket/key")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="QuickSight JSON .qs export with dependencies")
    parser.add_argument("--overrides", type=Path, help="planned AWS import override JSON")
    parser.add_argument(
        "--allow-manifest", action="append", required=True, type=allowed_manifest,
        help="allowed s3://bucket/key, repeat for additional locations",
    )
    args = parser.parse_args(argv)
    try:
        assets = load_bundle(args.bundle)
        overrides = load_overrides(args.overrides, assets["datasource"])
        checked, findings = check_bundle(assets, overrides, set(args.allow_manifest))
    except (OSError, ValueError, BadZipFile, NotImplementedError, RuntimeError) as exc:
        print(f"qs-preflight: {exc}", file=sys.stderr)
        return 2
    if findings:
        for finding in findings:
            print(finding, file=sys.stderr)
        return 1
    print(f"Checked {checked} S3 manifest binding(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
