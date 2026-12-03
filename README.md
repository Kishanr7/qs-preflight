# qs-preflight

Check that an Amazon QuickSight dashboard will use the intended S3 manifest
locations before importing its asset bundle. A missing override can leave one
dataset pointed at a development bucket even when every supplied override
points to production.

Requires Python 3.10 or newer. The CLI runs locally without AWS credentials.

```sh
python -m pip install https://github.com/Kishanr7/qs-preflight/releases/download/v0.1.0/qs_preflight-0.1.0-py3-none-any.whl
```

Run the check before your import step:

```sh
qs-preflight dashboard.qs --overrides prod-import.json \
  --allow-manifest s3://prod-reporting/manifests/sales.json \
  --allow-manifest s3://prod-reporting/manifests/returns.json
```

Pass a QuickSight JSON asset bundle exported with dependencies. The override
file is the JSON object you would pass to AWS CLI `--override-parameters`.
Omit `--overrides` to check the locations embedded in the bundle. The
allowlist matches complete S3 bucket and object keys.
If the import uses `PrefixForAllResources`, supply the prefixed data source IDs
in the override file as you would for the import.

The command follows dashboard, dataset, and data source references, then checks
the effective S3 manifest location. It shows the dependency path for an
unexpected location or unresolved asset. Exit code `0` means the checked S3
bindings passed. Exit code `1` means a binding failed or could not be resolved.
Exit code `2` means the input could not be read or had an unsupported shape.

The check covers S3 manifest locations in the bundle and planned overrides.
It skips data sources of other types and requires at least one S3 binding.
AWS access and the S3 objects named inside the manifests require separate
verification. The CLI reports dependencies that are absent from the bundle as
unresolved, including assets that exist only in the destination account.

## Try the demo

From a source checkout, install with `python -m pip install .` and run
`python examples/demo.py`. The synthetic bundle demonstrates the partial
migration error and the successful production override without making AWS calls.

## Development

Changes are reviewed through pull requests to `main`. Run the tests with
`python -m unittest discover -s tests -v`.
