import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from zipfile import ZipFile

from qs_preflight import main


DEV = "s3://dev-reporting/manifests/orders.json"
PROD = "s3://prod-reporting/manifests/orders.json"


def arn(kind, resource_id):
    return f"arn:aws:quicksight:us-east-1:111122223333:{kind}/{resource_id}"


def datasource(bucket):
    return {
        "type": "S3",
        "dataSourceParameters": {
            "s3Parameters": {
                "manifestFileLocation": {"bucket": bucket, "key": "manifests/orders.json"}
            }
        },
    }


def override(source_id, bucket="prod-reporting", key="manifests/orders.json"):
    return {
        "DataSourceId": source_id,
        "DataSourceParameters": {
            "S3Parameters": {"ManifestFileLocation": {"Bucket": bucket, "Key": key}}
        },
    }


class PreflightTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bundle = Path(temp.name) / "dashboard.qs"
        self.overrides = Path(temp.name) / "overrides.json"
        self.assets = {
            "dashboard/operations": {
                "definition": {
                    "dataSetIdentifierDeclarations": [
                        {"dataSetArn": arn("dataset", "sales")},
                        {"dataSetArn": arn("dataset", "returns")},
                    ]
                }
            },
            "dataset/sales": {
                "physicalTableMap": {"csv": {"s3Source": {"dataSourceArn": arn("datasource", "sales")}}}
            },
            "dataset/returns": {
                "physicalTableMap": {"csv": {"s3Source": {"dataSourceArn": arn("datasource", "returns")}}}
            },
            "datasource/sales": datasource("dev-reporting"),
            "datasource/returns": datasource("dev-reporting"),
        }

    def run_check(self, payload=None, allowed=PROD):
        with ZipFile(self.bundle, "w") as archive:
            for name, asset in self.assets.items():
                archive.writestr(f"{name}.json", json.dumps(asset))
        args = [str(self.bundle), "--allow-manifest", allowed]
        if payload is not None:
            self.overrides.write_text(json.dumps(payload), encoding="utf-8")
            args.extend(["--overrides", str(self.overrides)])
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(args)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_omitted_override_retains_development_manifest(self):
        code, _, errors = self.run_check({"DataSources": [override("sales")]})
        self.assertEqual(code, 1)
        self.assertIn(f"dashboard operations -> dataset returns -> data source returns: unexpected manifest {DEV}", errors)
        self.assertNotIn("dataset sales", errors)

    def test_complete_overrides_pass(self):
        code, output, errors = self.run_check({"DataSources": [override("sales"), override("returns")]})
        self.assertEqual((code, output.strip(), errors), (0, "Checked 2 S3 manifest binding(s).", ""))

    def test_exact_manifest_key_is_checked(self):
        code, _, errors = self.run_check(
            {"DataSources": [override("sales", key="wrong.json"), override("returns")]}
        )
        self.assertEqual(code, 1)
        self.assertIn("unexpected manifest s3://prod-reporting/wrong.json", errors)

    def test_missing_external_source_is_unresolved(self):
        del self.assets["datasource/returns"]
        code, _, errors = self.run_check({"DataSources": [override("sales")]})
        self.assertEqual(code, 1)
        self.assertIn("dashboard operations -> dataset returns -> data source returns: missing from bundle", errors)

    def test_unknown_or_duplicate_override_is_invalid(self):
        for entries in ([override("missing")], [override("sales"), override("sales")]):
            with self.subTest(entries=entries):
                code, _, errors = self.run_check({"DataSources": entries})
                self.assertEqual(code, 2)
                self.assertIn("data source", errors)

    def test_prefixed_overrides_resolve_original_bundle_ids(self):
        code, _, errors = self.run_check({
            "ResourceIdOverrideConfiguration": {"PrefixForAllResources": "prod-"},
            "DataSources": [override("prod-sales"), override("prod-returns")],
        })
        self.assertEqual((code, errors), (0, ""))

    def test_inherited_dataset_source_is_checked(self):
        self.assets["dataset/returns"] = {
            "logicalTableMap": {"parent": {"source": {"dataSetArn": arn("dataset", "base")}}}
        }
        self.assets["dataset/base"] = {
            "physicalTableMap": {"csv": {"s3Source": {"dataSourceArn": arn("datasource", "returns")}}}
        }
        code, _, errors = self.run_check({"DataSources": [override("sales")]})
        self.assertEqual(code, 1)
        self.assertIn("dataset returns -> dataset base -> data source returns", errors)

    def test_manifest_in_bundle_can_pass_without_overrides(self):
        code, _, errors = self.run_check(allowed=DEV)
        self.assertEqual((code, errors), (0, ""))

    def test_bundle_without_s3_bindings_fails(self):
        self.assets["datasource/sales"] = {"type": "ATHENA"}
        self.assets["datasource/returns"] = {"type": "ATHENA"}
        code, _, errors = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("no dashboard S3 manifest bindings found", errors)

    def test_invalid_zip_is_input_error(self):
        self.bundle.write_text("not a zip", encoding="utf-8")
        with redirect_stderr(io.StringIO()) as errors:
            code = main([str(self.bundle), "--allow-manifest", PROD])
        self.assertEqual(code, 2)
        self.assertIn("File is not a zip file", errors.getvalue())

    def test_cyclic_dataset_fails(self):
        self.assets["dataset/returns"]["logicalTableMap"] = {
            "self": {"source": {"dataSetArn": arn("dataset", "returns")}}
        }
        code, _, errors = self.run_check(allowed=DEV)
        self.assertEqual(code, 1)
        self.assertIn("cyclic dataset reference", errors)

    def test_credentials_only_override_keeps_manifest(self):
        code, _, errors = self.run_check({
            "DataSources": [{"DataSourceId": "sales", "Credentials": {"SecretArn": "example"}}]
        }, allowed=DEV)
        self.assertEqual((code, errors), (0, ""))

    def test_invalid_s3_override_cannot_fall_back_to_allowed_manifest(self):
        invalid = override("sales")
        del invalid["DataSourceParameters"]["S3Parameters"]["ManifestFileLocation"]["Key"]
        code, _, errors = self.run_check({"DataSources": [invalid]}, allowed=DEV)
        self.assertEqual(code, 1)
        self.assertIn("manifest location requires a bucket and key", errors)

    def test_distinct_arns_sharing_a_resource_id_are_ambiguous(self):
        self.assets["dataset/returns"]["physicalTableMap"]["second"] = {
            "s3Source": {"dataSourceArn": arn("datasource", "returns").replace("111122223333", "444455556666")}
        }
        code, _, errors = self.run_check(allowed=DEV)
        self.assertEqual(code, 2)
        self.assertIn("conflicting ARNs for datasource 'returns'", errors)

    def test_bundle_json_rejects_duplicate_fields(self):
        with ZipFile(self.bundle, "w") as archive:
            archive.writestr("dashboard/operations.json", '{"definition": {}, "definition": {}}')
        with redirect_stderr(io.StringIO()) as errors:
            code = main([str(self.bundle), "--allow-manifest", PROD])
        self.assertEqual(code, 2)
        self.assertIn("duplicate JSON field 'definition'", errors.getvalue())

    def test_bundle_rejects_conflicting_resource_id(self):
        self.assets["datasource/sales"]["dataSourceId"] = "an-unexpected-source"
        code, _, errors = self.run_check(allowed=DEV)
        self.assertEqual(code, 2)
        self.assertIn("has a conflicting resource ID", errors)
