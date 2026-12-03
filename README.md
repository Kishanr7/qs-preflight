# qs-preflight

Check that an Amazon QuickSight dashboard will use the intended S3 manifest
locations before importing its asset bundle. A missing override can leave one
dataset pointed at a development bucket even when every supplied override
points to production.

Requires Python 3.10 or newer. The CLI runs locally without AWS credentials.

```sh
python -m pip install .
qs-preflight dashboard.qs --overrides prod-import.json \
  --allow-manifest s3://prod-reporting/manifests/sales.json \
  --allow-manifest s3://prod-reporting/manifests/returns.json
```

Pass a QuickSight JSON asset bundle exported with dependencies. The override
file is the JSON object you would pass to AWS CLI `--override-parameters`.
Omit `--overrides` to check the locations embedded in the bundle. The
allowlist matches complete S3 bucket and object keys.

The command follows dashboard, dataset, and data source references, then checks
the effective S3 manifest location. It shows the dependency path for an
unexpected location or unresolved asset. Exit code `0` means the checked S3
bindings passed. Exit code `1` means a binding failed or could not be resolved.
Exit code `2` means the input could not be read or had an unsupported shape.

The check covers S3 manifest locations in the bundle and planned overrides.
It skips data sources of other types and requires at least one S3 binding.
AWS access, the contents of the manifests, and dependencies that exist only in
the destination account require separate verification.

Changes are reviewed through pull requests to `main`. Run the tests with
`python -m unittest discover -s tests -v`.
