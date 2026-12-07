from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess


def assert_private_state(path: Path) -> None:
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700
        return
    # Query real owner and DACL independently of the application's Win32 adapter.
    escaped = str(path).replace("'", "''")
    script = """
    $ErrorActionPreference = 'Stop'
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $paths = @('""" + escaped + """', (Split-Path -LiteralPath '""" + escaped + """'))
    $results = @(foreach ($path in $paths) {
        $acl = Get-Acl -LiteralPath $path
        $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) |
            ForEach-Object { @{
                sid = $_.IdentityReference.Value
                rights = [int]$_.FileSystemRights
                type = [int]$_.AccessControlType
                inherited = $_.IsInherited
                inheritance = [int]$_.InheritanceFlags
                propagation = [int]$_.PropagationFlags
            } })
        @{
            current_sid = $sid
            owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
            protected = $acl.AreAccessRulesProtected
            rules = $rules
        }
    })
    ConvertTo-Json -InputObject $results -Depth 5 -Compress
    """
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        check=True, capture_output=True, text=True,
    )
    for index, acl in enumerate(json.loads(result.stdout)):
        assert acl["owner"] == acl["current_sid"]
        assert acl["protected"] is True
        assert acl["rules"] == [{
            "sid": acl["current_sid"], "rights": 0x1F01FF, "type": 0,
            "inherited": False, "inheritance": 0 if index == 0 else 3, "propagation": 0,
        }]
