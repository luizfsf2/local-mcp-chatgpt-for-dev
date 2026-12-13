"""Import error diagnostics retain fixed categories, never raw exception text."""
import unittest
from unittest.mock import patch

from herdr_bridge import dedicated_adapter as adapter
from herdr_bridge.dedicated_registry import RegistryError


class ImportDiagnosticTests(unittest.TestCase):
    def test_import_categories_are_sanitized(self):
        cases = [
            (ModuleNotFoundError("private fixture", name="openai_codex"), "SDK_MODULE_MISSING"),
            (ModuleNotFoundError("private fixture", name="openai_codex.client"), "SDK_SUBMODULE_MISSING"),
            (ModuleNotFoundError("private fixture", name="some_dependency"), "DEPENDENCY_MODULE_MISSING"),
            (ImportError("DLL load failed: private fixture"), "DLL_LOAD_FAILED"),
            (ImportError("private fixture"), "IMPORT_SYMBOL_OR_INITIALIZATION_FAILED"),
        ]
        for error, reason in cases:
            with self.subTest(reason=reason), patch.object(adapter, "event") as event:
                with self.assertRaisesRegex(RegistryError, "^SDK_IMPORT:IMPORT_FAILED$"):
                    with adapter.diagnostic_step("SDK_IMPORT"):
                        raise error
                event.assert_any_call("SDK_IMPORT", "inspect", reason=reason)
                self.assertNotIn("private fixture", repr(event.call_args_list))
                self.assertNotIn("some_dependency", repr(event.call_args_list))
