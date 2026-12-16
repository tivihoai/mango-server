"""Static regression tests for Windows installer 2.2.3 + 2.2.4 fixes.

2.2.3 real install 2026-12-17: standard setup had no Server hostname
field and silently used the example host; step 8 died reading
__init__.py after ACL tightening; GUI password was on the PowerShell
command line/transcript.

2.2.4 real install 2026-12-17 (DESKTOP-NFBO03M): installer reported
success but Task MangoClient (SYSTEM, pythonw.exe) returned
LastTaskResult=2147942405 (0x80070005) and the client never enrolled.
Root cause: ACL tightening with icacls /grant:r ... /T left child
FILES (python\\pythonw.exe) with an empty DACL while the root folder
looked correct.
"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CS = (ROOT / "client-setup-2.0/MangoClientSetup.cs").read_text(encoding="utf-8")
PS = (ROOT / "client-setup-2.0/install_client.ps1").read_text(encoding="utf-8-sig")
BUILD = (ROOT / "client-setup-2.0/build_client_setup.ps1").read_text(encoding="utf-8-sig")


class Installer224(unittest.TestCase):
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
        self.assertLess(PS.index('$clientVersion = "2.2.4"'), PS.index("6b. Siet ACL"))

    def test_version_strings(self):
        self.assertIn('VERSION = "2.2.4"',
                      (ROOT / "client-2.0/client/mangoclient/__init__.py").read_text(encoding="utf-8"))
        self.assertIn('VERSION = "2.2.4"',
                      (ROOT / "client-2.0/client/mangoengine/server_tools.py").read_text(encoding="utf-8"))
        self.assertIn("Mango Client 2.2.4", CS)
        self.assertIn('$clientVersion = "2.2.4"', PS)
        self.assertIn('[string]$Version = "2.2.4"', BUILD)
        self.assertNotIn("Copy code Client 2.1.1", PS)
        self.assertIn("Copy code Client $clientVersion", PS)

    def test_public_guard_and_preconfigured(self):
        self.assertIn("PUBLIC_GUARD", BUILD)
        self.assertIn("PreconfiguredHost", BUILD)
        self.assertIn("__MANGO_PRECONFIGURED_HOST__", CS)
        self.assertNotIn("mango.example.com", CS)

    # --- 2.2.4 ACL root fix ---
    def test_acl_grant_root_without_T_and_reset_children(self):
        code_lines = [ln for ln in PS.splitlines()
                      if ln.strip() and not ln.strip().startswith("#")]
        grant_lines = [ln for ln in code_lines if "/grant:r" in ln]
        self.assertTrue(grant_lines, "no icacls /grant:r line found")
        for ln in grant_lines:
            self.assertNotIn("/T", ln,
                             "grant:r with /T empties child-file DACLs (2.2.3 bug)")
        # children reset to inherit from the tightened root
        self.assertIn('icacls "$InstallDir\\*" /reset /T /C', PS)
        # root itself must not be reset in code (that would undo the
        # tightening by inheriting from the parent folder)
        for ln in code_lines:
            self.assertNotRegex(ln, r"icacls \$InstallDir /reset",
                                "resetting the root undoes ACL tightening")

    def test_acl_sample_verified_contains_system(self):
        self.assertIn("python\\pythonw.exe", PS)
        self.assertIn("run_client.py", PS)
        self.assertIn("Get-Acl", PS)
        self.assertIn("SYSTEM", PS)
        # warning carries the manual fix command
        self.assertIn("icacls $InstallDir\\* /reset /T /C", PS)

    def test_step7_access_denied_or_no_log_not_success(self):
        self.assertIn("2147942405", PS)
        self.assertIn("-2147024891", PS)  # signed form of 0x80070005
        self.assertIn("$lastTaskResult", PS)
        self.assertIn("$installIncomplete", PS)
        self.assertIn("CAI CHUA HOAN TAT", PS)
        # incomplete summary comes before the success summary branch
        self.assertLess(PS.index("CAI CHUA HOAN TAT"), PS.index("=== XONG"))
        # manual fix + rerun task are printed
        self.assertIn("Start-ScheduledTask -TaskName MangoClient", PS)
        # incomplete install exits non-zero so the GUI shows an error
        tail = PS.split("CAI CHUA HOAN TAT", 1)[1]
        self.assertIn("exit 1", tail.split("=== XONG")[0])

    def test_build_acl_guard(self):
        self.assertIn("ACL_GUARD", BUILD)
        self.assertIn("2147942405", BUILD)


if __name__ == "__main__":
    unittest.main()
