# Copyright (C) 2026 EQQX2. SPDX-License-Identifier: GPL-3.0-or-later
"""Every PowerShell script, and the update script built into installer/setup.cpp, must parse. Uses PowerShell's own
parser only: nothing is run. Skipped where no PowerShell is installed (set RGB_PWSH to a pwsh binary to force one).

  python -m unittest discover -s tests -v
"""
import base64
import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PWSH = os.environ.get("RGB_PWSH") or shutil.which("pwsh") or shutil.which("powershell")
PARSE = """$out = @{}
foreach ($f in $args) {
    $t = $null; $e = $null
    [System.Management.Automation.Language.Parser]::ParseFile($f, [ref]$t, [ref]$e) | Out-Null
    $out[$f] = @($e | ForEach-Object { "line $($_.Extent.StartLineNumber): $($_.Message)" })
}
$out | ConvertTo-Json -Depth 3 -Compress
"""


@unittest.skipUnless(PWSH, "no PowerShell here")
class ScriptsParseTest(unittest.TestCase):
    def test_every_script_parses(self):
        files = [os.path.join(ROOT, f) for f in ("install.ps1", "uninstall.ps1", "package.ps1", "fetch-openrgb.ps1",
                                                  os.path.join("installer", "build.ps1"))]
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(ROOT, "installer", "setup.cpp"), encoding="utf-8") as f:
                src = f.read()
            update = os.path.join(tmp, "update.ps1")
            with open(update, "w", encoding="utf-8") as f:
                f.write(src[src.index('R"PS(') + 5:src.index(')PS"')])
            files.append(update)
            parser = os.path.join(tmp, "parse.ps1")
            with open(parser, "w", encoding="utf-8") as f:
                f.write(PARSE)
            r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", parser, *files],
                               capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        errors = {os.path.basename(f): e for f, e in json.loads(r.stdout).items() if e}
        self.assertEqual(errors, {})


# Defines only Test-InProgramFiles, taken from install.ps1, and calls it: the script itself is not run (it elevates).
PROTECTED = """$ast = [System.Management.Automation.Language.Parser]::ParseFile($args[0], [ref]$null, [ref]$null)
$fn = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $n.Name -eq 'Test-InProgramFiles' }, $true)
if (-not $fn) { throw 'install.ps1 has no Test-InProgramFiles' }
Invoke-Expression $fn.Extent.Text
$env:ProgramFiles = 'C:\\Program Files'; $env:ProgramW6432 = 'C:\\Program Files'
@('C:\\Program Files\\EqRGB', 'C:\\program files\\EqRGB', 'C:\\Program FilesX\\EqRGB', 'D:\\EqRGB') |
    ForEach-Object { "$(Test-InProgramFiles $_)" }
"""


@unittest.skipUnless(PWSH and os.name == "nt", "needs Windows PowerShell")
class InstallFolderTest(unittest.TestCase):
    def test_only_folders_inside_program_files_count_as_protected(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = os.path.join(tmp, "probe.ps1")
            with open(probe, "w", encoding="utf-8") as f:
                f.write(PROTECTED)
            r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", probe,
                                os.path.join(ROOT, "install.ps1")], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split(), ["True", "True", "False", "False"])


# A folder or user name may hold any of these: PowerShell ends a '...' string at the curly quotes too.
AWKWARD = "C:\\Users\\O'Brien\\D\u2019Angelo \u2018\u201a\u201b $env:TEMP `n; throw 'ran' \""
QUOTE_PROBE = """#include <cstdio>
#include <string>
%s
int main() {
    std::wstring s = L"$x = " + ps_quote(L"%s") + L"\\n[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($x))\\n";
    FILE *f = fopen("probe.ps1", "wb");
    fputs("\\xef\\xbb\\xbf", f);
    for (wchar_t c : s) {  // UTF-8, so the same on Windows and Linux
        if (c < 0x80) fputc(c, f);
        else if (c < 0x800) { fputc(0xC0 | c >> 6, f); fputc(0x80 | (c & 63), f); }
        else { fputc(0xE0 | c >> 12, f); fputc(0x80 | (c >> 6 & 63), f); fputc(0x80 | (c & 63), f); }
    }
    return fclose(f);
}
"""


@unittest.skipUnless(PWSH and shutil.which("g++"), "needs PowerShell and g++")
class SetupQuoteTest(unittest.TestCase):
    def test_setup_passes_any_path_to_powershell_unchanged(self):
        with open(os.path.join(ROOT, "installer", "setup.cpp"), encoding="utf-8") as f:
            src = f.read()
        start = src.index("static std::wstring ps_quote(")
        fn = src[start:src.index("\n}\n", start) + 3]
        literal = "".join(c if c.isascii() and c not in '\\"' else "\\" + c if c.isascii() else "\\u%04x" % ord(c)
                          for c in AWKWARD)
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "probe.cpp"), "w", encoding="ascii") as f:
                f.write(QUOTE_PROBE % (fn, literal))
            subprocess.run(["g++", "-std=c++17", *(["-static"] if os.name == "nt" else []), "-o", "probe.exe", "probe.cpp"], cwd=tmp, check=True, timeout=120)
            subprocess.run([os.path.join(tmp, "probe.exe")], cwd=tmp, check=True, timeout=30)
            r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                                os.path.join(tmp, "probe.ps1")], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(base64.b64decode(r.stdout.strip()).decode("utf-8"), AWKWARD)


if __name__ == "__main__":
    unittest.main()
