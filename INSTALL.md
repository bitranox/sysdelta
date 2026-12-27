# Installation Guide

> The CLI stack uses `rich-click`, which bundles `rich` styling on top of click-style ergonomics.

This guide collects every supported method to install `sysdelta`, including
isolated environments and system package managers. Pick the option that matches your workflow.


## We recommend `uv` to install the package

### `uv` = Ultra-fast Python package manager

> lightning-fast replacement for `pip`, `venv`, `pip-tools`, and `poetry`
written in Rust, compatible with PEP 621 (`pyproject.toml`)

### `uvx` = On-demand tool runner

> runs tools temporarily in isolated environments without installing them globally


## Install uv (if not already installed)

```bash
# macOS/Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

## One-shot run via uvx (no install needed)

```bash
uvx sysdelta@latest --help
```

## Persistent install as CLI tool

```bash
# install the CLI tool (isolated environment, added to PATH)
uv tool install sysdelta

# upgrade to latest
uv tool upgrade sysdelta
```

## Install as project dependency

```bash
uv venv && source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1
uv pip install sysdelta
```

## Verify installation

After any install method, confirm the CLI is available:

```bash
sysdelta --version
```

---

## Installation via pip

```bash
# optional, install in a venv (recommended)
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
# install from PyPI
pip install sysdelta
# optional install from GitHub
pip install "git+https://github.com/bitranox/sysdelta"
# optional development install from local
pip install -e ".[dev]"
# optional install from local runtime only:
pip install .
```

## Windows program (no Python needed)

Starting with version 1.0.0, each release on the
[releases page](https://github.com/bitranox/sysdelta/releases) carries
`sysdelta-<version>-windows-x86_64.zip`: the folder `sysdelta-<version>` with `sysdelta.exe` and the
libraries it needs. It is built for 64-bit Windows. On Linux and macOS install sysdelta from PyPI.

1. Download the zip and `SHA256SUMS` into the same folder.
2. Check that the zip is the one that was published. In PowerShell, in that folder, with the
   version you downloaded:

   ```powershell
   $zip = "sysdelta-1.0.0-windows-x86_64.zip"
   Select-String -Path SHA256SUMS -SimpleMatch "$((Get-FileHash $zip).Hash)  $zip"
   ```

   It prints the line of your file. If it prints nothing, the file is damaged or is not the
   published one: delete it and do not run it.
3. Unpack the zip and start `sysdelta.exe` from a terminal in the unpacked folder:

   ```powershell
   Expand-Archive $zip .
   .\sysdelta-1.0.0\sysdelta.exe --help
   ```

`sysdelta.exe` works only next to the files it came with, so move or copy the whole folder. There
is nothing to install; to remove the program, delete the folder.

sysdelta is a command-line program: started by a double-click, its window closes again after a
moment. It needs no administrator rights to start; what it can read depends on yours.

The program is not signed. The check in step 2 tells you whether you have the published file. If you
unpack the zip in Explorer and double-click the program, Windows shows "Windows protected your PC"
and names an unknown publisher; "More info" and then "Run anyway" starts it. Started from a terminal
as in step 3, it runs without that question. A virus scanner may still ask about it. The first start
after unpacking can take ten seconds or more, later ones are faster.

## Per-User Installation (No Virtualenv) - from local

```bash
# install from PyPI
pip install --user sysdelta
# optional install from GitHub
pip install --user "git+https://github.com/bitranox/sysdelta"
# optional install from local
pip install --user .
```

> Note: This respects PEP 668. Avoid using it on system Python builds marked as
> "externally managed". Ensure `~/.local/bin` (POSIX) is on your PATH so the CLI is available.

## pipx (Isolated CLI-Friendly Environment)

```bash
# install pipx via pip
python -m pip install pipx
# optional install pipx via apt
sudo apt install pipx
# install via pipx from PyPI
pipx install sysdelta
# optional install via pipx from GitHub
pipx install "git+https://github.com/bitranox/sysdelta"
# optional install from local
pipx install .
pipx upgrade sysdelta
# install from Git tag
pipx install "git+https://github.com/bitranox/sysdelta@v1.1.0"
```

## From Build Artifacts

```bash
python -m build
pip install dist/sysdelta-*.whl
pip install dist/sysdelta-*.tar.gz   # sdist
```

## Poetry or PDM Managed Environments

```bash
# Poetry
poetry add sysdelta     # as dependency
poetry install                          # for local dev

# PDM
pdm add sysdelta
pdm install
```

## Install Directly from Git

```bash
pip install "git+https://github.com/bitranox/sysdelta"
```

## System Package Managers (Optional Distribution Channels)

- Use [fpm](https://fpm.readthedocs.io/) to repackage the Python wheel into `.deb` or `.rpm` for distribution via `apt` or `yum`/`dnf`.

All methods register both the `sysdelta` and
`sysdelta` commands on your PATH.
