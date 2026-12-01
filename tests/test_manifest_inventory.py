from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent.analysis.discovery import discover_namespaces
from agent.analysis.manifest_inventory import (
    analyze_manifest_inventory,
    render_manifest_inventory_md,
)
from agent.i18n import clear_report_language, set_report_language


class ManifestInventoryTests(unittest.TestCase):
    def setUp(self) -> None:
        set_report_language("pt-br")

    def tearDown(self) -> None:
        clear_report_language()

    def test_inventory_reads_nested_yaml_and_only_reports_kind_counts(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "shiftwise-ai"
            nested = root / "resources" / "other" / "nested"
            nested.mkdir(parents=True)
            (nested / "objects.yaml").write_text(
                """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: app
---
apiVersion: v1
kind: Secret
metadata:
  name: hidden
stringData:
  password: do-not-report-this-value
""",
                encoding="utf-8",
            )
            (nested / "custom.yml").write_text(
                "apiVersion: example.io/v1\nkind: CustomResource\nmetadata:\n  name: sample\n",
                encoding="utf-8",
            )
            (nested / "invalid.yaml").write_text("kind: [", encoding="utf-8")

            namespace = discover_namespaces(root)[0]
            inventory = analyze_manifest_inventory(namespace)
            report = render_manifest_inventory_md(namespace.name, inventory)

        self.assertEqual(inventory.files, 3)
        self.assertEqual(inventory.documents, 3)
        self.assertEqual(inventory.parse_errors, 1)
        self.assertEqual(
            dict(inventory.kinds),
            {"Deployment": 1, "Secret": 1, "CustomResource": 1},
        )
        self.assertNotIn("do-not-report-this-value", report)
        self.assertIn("CustomResource", report)


if __name__ == "__main__":
    unittest.main()
