# Installation

sysdelta runs on Windows, Linux and macOS. Pick one way:

- with uv, on all three systems: the next two sections;
- on 64-bit Windows also as a [program that needs no Python](#windows-program-no-python-needed) and no
  uv.

## Install or update uv

Linux and macOS:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

You already have uv? Update it:

```bash
uv self update
```

If that answers "Self-update is only available for uv binaries installed via the standalone
installation scripts", a package manager installed uv: update it there, for example with
`brew upgrade uv` or `winget upgrade astral-sh.uv`.

## Install sysdelta

sysdelta runs on Python 3.15. You do not need to install Python yourself, uv brings it along:

```bash
uv tool install --managed-python --python 3.15 --exclude-newer "7 days" --exclude-newer-package "sysdelta=false" --exclude-newer-package "lib-cli-exit-tools=false" --exclude-newer-package "lib-layered-config=false" --exclude-newer-package "lib-log-rich=false" --exclude-newer-package "lib-registry=false" --exclude-newer-package "igittigitt=false" --exclude-newer-package "fake-winreg=false" sysdelta
```

- `--managed-python --python 3.15`: uv downloads its own Python 3.15. The Python of your system is
  not used or changed.
- `--exclude-newer "7 days"`: a cooldown. Packages released in the last seven days are skipped, so a
  hijacked release that is pulled within that time never reaches you.
- `--exclude-newer-package "sysdelta=false"`: the cooldown applies to the dependencies, not to
  sysdelta itself. The other packages named this way come from the same author.

If the shell does not find the command afterwards, run `uv tool update-shell` and open a new shell.
Check it with:

```bash
sysdelta --version
```

Try it without installing:

```bash
uvx --managed-python --python 3.15 --exclude-newer "7 days" --exclude-newer-package "sysdelta=false" --exclude-newer-package "lib-cli-exit-tools=false" --exclude-newer-package "lib-layered-config=false" --exclude-newer-package "lib-log-rich=false" --exclude-newer-package "lib-registry=false" --exclude-newer-package "igittigitt=false" --exclude-newer-package "fake-winreg=false" sysdelta --help
```

## Windows program (no Python needed)

Each release of sysdelta on the [releases page](https://github.com/bitranox/sysdelta/releases) carries a
zip whose name ends in `-windows-x86_64.zip`. It holds one folder with `sysdelta.exe` and the libraries
it needs, for 64-bit Windows. (The older releases there are the former tool, `fingerprint`.)

This downloads the latest release into the current folder, checks it and unpacks it. Paste it into
PowerShell:

```powershell
& {
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$release = Invoke-RestMethod "https://api.github.com/repos/bitranox/sysdelta/releases/latest"
$zip = $release.assets | Where-Object name -Like "sysdelta-*-windows-x86_64.zip"
$sums = $release.assets | Where-Object name -EQ "SHA256SUMS"
Invoke-WebRequest $zip.browser_download_url -OutFile $zip.name -UseBasicParsing
Invoke-WebRequest $sums.browser_download_url -OutFile SHA256SUMS -UseBasicParsing
$line = Get-Content SHA256SUMS | Where-Object { ($_ -split "\s+\*?", 2)[1] -eq $zip.name }
$expected = ($line -split "\s+")[0]
if ((Get-FileHash $zip.name -Algorithm SHA256).Hash -ne $expected) { throw "Checksum mismatch: delete $($zip.name)" }
Expand-Archive $zip.name .
}
```

It stops before unpacking when the checksum differs or the list does not hold the file. The checksum
shows that you have the published file. It does not prove who made it: the program is not signed.

Then start it from the terminal, in the new folder `sysdelta-<version>`:

```powershell
.\sysdelta.exe --help
```

`sysdelta.exe` works only next to the files it came with, so move or copy the whole folder. It needs no
administrator rights to start; what it can read depends on yours. The first start after unpacking can
take ten seconds or more, later ones are faster.

If you unpack the zip in Explorer and double-click the program, Windows shows "Windows protected your
PC" and names an unknown publisher; "More info" and then "Run anyway" starts it. Its window closes again
after a moment, because sysdelta is a command-line program. Started from a terminal as above, it runs
without that question. A virus scanner may still ask about it.

## Update

```bash
uv tool upgrade sysdelta
```

The Python version and the cooldown you installed with are kept. For the Windows program, download the
new zip and delete the old folder.

## Uninstall

```bash
uv tool uninstall sysdelta
```

For the Windows program, delete its folder.

Two things stay behind. sysdelta creates configuration files only when you run `sysdelta config-deploy`;
[CONFIG.md](CONFIG.md#file-locations) lists where they lie. `sysdelta procmon` keeps its working files in
a cache folder, `%LOCALAPPDATA%\sysdelta` on Windows, `~/Library/Caches/sysdelta` on macOS and
`~/.cache/sysdelta` on Linux. Delete them if you no longer need them.
