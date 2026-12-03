"""Run a fully offline migration example with the installed qs-preflight CLI."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile


def demo(directory):
    arn = "arn:aws:quicksight:us-east-1:111122223333:"
    sources = ("sales", "returns")
    assets = {"dashboard/operations": {
        "definition": {"dataSetIdentifierDeclarations": [
            {"identifier": source, "dataSetArn": f"{arn}dataset/{source}"}
            for source in sources
        ]}
    }}
    overrides = []
    for source in sources:
        key = f"manifests/{source}.json"
        assets[f"dataset/{source}"] = {"physicalTableMap": {
            "csv": {"s3Source": {"dataSourceArn": f"{arn}datasource/{source}"}}
        }}
        assets[f"datasource/{source}"] = {
            "type": "S3",
            "dataSourceParameters": {"s3Parameters": {
                "manifestFileLocation": {"bucket": "dev-reporting", "key": key}
            }},
        }
        overrides.append({"DataSourceId": source, "DataSourceParameters": {"S3Parameters": {
            "ManifestFileLocation": {"Bucket": "prod-reporting", "Key": key}
        }}})

    bundle = directory / "dashboard.qs"
    with ZipFile(bundle, "w") as archive:
        for name, asset in assets.items():
            archive.writestr(f"{name}.json", json.dumps(asset))
    plan = directory / "override.json"
    command = ["qs-preflight", str(bundle), "--overrides", str(plan)]
    for source in sources:
        command.extend(["--allow-manifest", f"s3://prod-reporting/manifests/{source}.json"])

    plan.write_text(json.dumps({"DataSources": overrides[:1]}), encoding="utf-8")
    print("Partial migration (expect exit 1):", flush=True)
    if subprocess.run(command, cwd=directory, check=False).returncode != 1:
        raise SystemExit("The partial migration did not fail as expected")

    plan.write_text(json.dumps({"DataSources": overrides}), encoding="utf-8")
    print("Complete migration (expect exit 0):", flush=True)
    subprocess.run(command, cwd=directory, check=True)


if __name__ == "__main__":
    with TemporaryDirectory() as temporary_directory:
        demo(Path(temporary_directory))
