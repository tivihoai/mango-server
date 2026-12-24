"""Static regression tests for Windows installer 2.3.0 fixes.

Real install 2026-12-17: standard setup had no Server hostname field and
silently used the example host; step 8 died reading __init__.py after ACL
tightening; GUI password was on the PowerShell command line/transcript.
"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CS = (ROOT / "client-setup-2.0/MangoClientSetup.cs").read_text(encoding="utf-8")
PS = (ROOT / "client-setup-2.0/install_client.ps1").read_text(encoding="utf-8-sig")
BUILD = (ROOT / "client-setup-2.0/build_client_setup.ps1").read_text(encoding="utf-8-sig")


class Installer223(unittest.TestCase):
    def test_hostname_field_always_present(self):
        self.assertIn("_hostBox", CS)
        self.assertIn("_portBox", CS)
        self.assertNotIn("#if CUSTOM_HOST\n        private readonly TextBox _hostBox", CS)
        self.assertIn("Server hostname", CS)

    def test_example_host_rejected_gui_and_ps1(self):
        for text in (CS, PS):
            self.assertIn("example.com", text)
            self.assertIn("your-server.", text)
        self.assertNotIn('PsQuote("your-server.example.com")', CS)

    def test_password_not_on_command_line(self):
        self.assertNotIn("-GuiPassword", CS)
        self.assertIn('EnvironmentVariables["MANGO_GUI_PASSWORD"]', CS)
        self.assertIn("$env:MANGO_GUI_PASSWORD", PS)

    def test_step8_does_not_read_install_dir(self):
        step8 = PS.split("8/8 - Dang ky Mango Client", 1)[1]
        self.assertNotIn("Select-String", step8)
        self.assertNotIn("mangoclient\\__init__.py", step8)
        # version captured from source package before ACL step
        self.assertLess(PS.index("$clientVersion ="), PS.index("6b. Siet ACL"))

    def test_version_strings(self):
        version = re.search(r'VERSION = "([0-9.]+)"', (ROOT / "client-2.0/client/mangoclient/__init__.py").read_text(encoding="utf-8")).group(1)
        self.assertIn(f"Mango Client {version}", CS)
        self.assertIn(f'$clientVersion = "{version}"', PS)
        self.assertNotIn("Copy code Client 2.1.1", PS)
        self.assertIn("Copy code Client $clientVersion", PS)

    def test_public_guard_and_preconfigured(self):
        self.assertIn("PUBLIC_GUARD", BUILD)
        self.assertIn("PreconfiguredHost", BUILD)
        self.assertIn("__MANGO_PRECONFIGURED_HOST__", CS)
        self.assertNotIn("htpc.info", CS)


if __name__ == "__main__":
    unittest.main()
