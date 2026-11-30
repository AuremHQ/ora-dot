# Signing the ORA dot installer

`ORADotSetup.exe` is built unsigned by default. An unsigned installer shows
the Microsoft Defender SmartScreen warning — "Windows protected your PC" —
on first run. Signing it with a publicly trusted code signing certificate
shows the verified publisher name ("Polaris Built Inc.") instead of
"Unknown publisher" and starts building SmartScreen reputation.

## Honest expectation

Signing does **not** remove the warning on the very first downloads.
Microsoft removed the EV instant-bypass in 2024: OV- and EV-signed files
now build SmartScreen reputation the same way, through download volume and
clean installs over time (weeks, potentially hundreds of installs). Sign
every release with the same certificate so reputation accumulates. Do not
buy an EV certificate for SmartScreen — it buys nothing here (EV only
matters for kernel-mode driver signing). See the research note for the
OV-vs-EV comparison and current prices; the recommendation is an **OV
certificate (SSL.com, $129/yr)**.

A self-signed certificate does NOT fix SmartScreen. There is no free
publicly trusted code signing certificate.

## Signing during the build (optional)

Set one of these before running `installer/build-installer.ps1`:

```powershell
# Certificate in the Windows cert store (USB token plugged in):
$env:ORA_DOT_SIGN_THUMBPRINT = "<thumbprint>"
.\installer\build-installer.ps1

# Or a .pfx file (only if your CA issued one):
$env:ORA_DOT_SIGN_PFX = "C:\path\to\cert.pfx"
$env:ORA_DOT_SIGN_PFX_PASSWORD = "<password>"
.\installer\build-installer.ps1
```

Parameters work too: `-SignThumbprint <thumbprint>`, `-SignPfx <path>`,
`-SignPfxPassword <password>`. If both a thumbprint and a PFX are set,
the thumbprint wins. With nothing configured the script prints
"Signing skipped" and the build stays unsigned, exactly as before.

The script finds `signtool.exe` on PATH, or under
`C:\Program Files (x86)\Windows Kits\10\bin\<version>\x64\` (Windows SDK
or VS Build Tools). If signing was requested and signtool is missing, the
build fails loudly instead of silently shipping unsigned.

Since June 2023 all code signing keys must live on FIPS 140-2 Level 2
hardware (USB token) or a compliant cloud HSM. With a USB token, plug it
into the build PC before running the build. The signature is timestamped
(RFC 3161, `http://timestamp.digicert.com`) so it stays valid after the
certificate itself expires. Certificates last at most 460 days — renew
and re-sign on that cycle.

## Signing an already-built .exe by hand

```powershell
# Find signtool (adjust the version folder to what is installed):
$signtool = "C:\Program Files (x86)\Windows Kits\10\bin\10.0.22621.0\x64\signtool.exe"

# Certificate in the Windows cert store (thumbprint, no spaces):
& $signtool sign /fd SHA256 /td SHA256 /tr http://timestamp.digicert.com /sha1 <thumbprint> ORADotSetup.exe

# Or a .pfx file:
& $signtool sign /f <file.pfx> /p <password> /fd SHA256 /td SHA256 /tr http://timestamp.digicert.com ORADotSetup.exe

# Verify:
& $signtool verify /pa /v ORADotSetup.exe
```

## How to check a signature

- Windows: right-click the `.exe` → Properties → **Digital Signatures**
  tab → the signer and timestamp are listed there.
- Command line: `signtool verify /pa /v ORADotSetup.exe` (exit code 0 =
  valid).
- PowerShell: `(Get-AuthenticodeSignature .\ORADotSetup.exe).Status`
  should print `Valid`, and `.SignerCertificate.Subject` shows the
  publisher name.

## Why the uninstaller is not signed

`Uninstall.exe` is created by NSIS on the user's PC at install time
(`WriteUninstaller` in `installer/ora-dot.nsi`), so no uninstaller file
exists at build time to sign. SmartScreen checks downloaded files; the
uninstaller is created locally and is not a download, so it is not
subject to the same check. Only `ORADotSetup.exe` is signed.
