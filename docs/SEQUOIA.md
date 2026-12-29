# macOS Sequoia (15.x) notes — aezrie fork

This fork targets **macOS Sequoia 15.x on x86_64** (HP Laptop 17-cp0xxx, Realtek
RTL8821CE `10ec:c821`). It is based on JoMei9019-real/AirPort-RTW **1.3.1**
(GPL-2.0). The driver keeps the Ventura-era `IO80211FamilyLegacy` ABI, so on
Sequoia it runs on top of the same restored legacy Wi-Fi stack used by upstream
on Sonoma 14.4+/Sequoia/Tahoe.

> Status: CI-built (Linux cross-compiled artifact available; canonical macOS
> build queued); **not yet hardware-tested on Sequoia** by this fork. Validate
> after macOS is installed.

## What Sequoia needs in OpenCore

`Kernel -> Add` (top to bottom):

1. `Lilu.kext`
2. `AMFIPass.kext`
3. `IOSkywalkFamily.kext` (OCLP payload)
4. `IO80211FamilyLegacy.kext` (OCLP payload — keep its PlugIns intact)
5. `AirPortRTW.kext` (this fork's build)

`Kernel -> Block`:

| Identifier | Strategy | Enabled | MinKernel | MaxKernel |
|---|---|---|---|---|
| `com.apple.iokit.IOSkywalkFamily` | `Exclude` | true | `24.0.0` | `24.99.99` |

Other settings:

- `Misc -> Security -> SecureBootModel = Disabled`
- Do **not** add `IO80211ElCap` or `corecaptureElCap` entries.
- Do **not** load Feixiao's old `rtw88.kext`, another `AirPortRTW.kext`, or
  `AirPort_RTW88.kext` alongside this driver.
- Use OCLP Wi-Fi payload versions compatible with your exact Sequoia release
  (for example `IOSkywalkFamily-v1.2.1`, `IO80211FamilyLegacy-v1.0.1`,
  `AMFIPass-v1.4.1` as shipped together in OCLP's `payloads/Kexts/Wifi`).

## Reliability boot arguments

Start with the upstream defaults for RTL8821CE and change one at a time:

```
-rtwnoautoroam -rtwnoawdlhop
```

Add `-rtwswscan` only if scans correlate with drops; `-rtwsaeswccmp` only as a
WPA3 data-path diagnostic. See upstream `docs/BOOT-ARGS.txt`.

## Build (GitHub Actions, no local macOS needed)

`.github/workflows/native-build.yml` has four jobs:

| Job | Runner | Result |
|---|---|---|
| `compile-check` | `ubuntu-latest` | Cross-compiles every kext object + SAE archive, runs all driver regression scripts, checks scalar CCMP (no SIMD registers/static init) |
| `linux-package` | `ubuntu-latest` | Links and packages the kext with Apple `ld64` (cctools-port) and `llvm-objdump`-backed stack-budget check; uploads artifact `AirPortRTW-1.3.1-linux` |
| `build` | `macos-15-intel` | Canonical Xcode build; uploads artifact `AirPortRTW-1.3.1` |
| `publish` | `ubuntu-latest` | Releases the macOS-built artifact (needs `build`) |

### Linux cross-compiled artifact (available now)

GitHub-hosted macOS runners are frequently unavailable (all `macos-15-intel`
runs on 2026-12-29 were queued and cancelled after ~15 min with zero steps), so
the kext is also linked on `ubuntu-latest` with:

- `clang -target x86_64-apple-macos13.0` against pinned MacKernelSDK;
- `tpoechtrager/cctools-port` (`1035.1.102-ld64-957.1`) providing Apple `ld64`
  and `libtool` (LLVM `ld64.lld` is **not** used: it emits a chained-fixup
  `MH_BUNDLE`, not a kxld-compatible `MH_KEXT_BUNDLE`);
- `tpoechtrager/apple-libdispatch` built with clang for cctools;
- `scripts/package-release.py` for packaging and verification.

Current artifact: run
[`52583423458`](https://github.com/aezrie/AirPort-RTW/actions/runs/52583423458)
at commit `7223884`, job `linux-package`:

```sh
gh run download 52583423458 -R aezrie/AirPort-RTW -n AirPortRTW-1.3.1-linux -D ./artifact-linux
# AirPortRTW-1.3.1.zip
# SHA-256: FC166B791E8E47337E034BB926A9E1954C93FA94EA852438334124E9C9D81176
python3 scripts/package-release.py --verify ./artifact-linux/AirPortRTW-1.3.1.zip
# PASS: release ZIP contains only AirPortRTW.kext and BOOT-ARGS.txt; ...
```

Validated on 2026-12-29:

- `package-release.py --verify` passes (version 1.3.1, x86_64, file modes,
  GPL/SAE/mbedTLS/hostap notices, all four boot arguments).
- Mach-O header matches the official upstream 1.3.1 binary structurally:
  `MH_KEXT_BUNDLE` (`0xB`), x86_64, 7 load commands / 1160 bytes
  (`LC_SEGMENT_64` x3, `LC_SYMTAB`, `LC_DYSYMTAB`, `LC_UUID`,
  `LC_SOURCE_VERSION`), flags `NOUNDEFS | DYLDLINK | TWOLEVEL` (`0x85`),
  680 undefined symbols.
- All driver regression tests pass, including `check_watchdog.py`,
  `check_stack_budget.py` (via an `llvm-objdump`-formatted `otool` shim) and
  scalar-CCMP checks (`llvm-objdump`/`llvm-nm`).

Caveats: the Linux build differs from upstream only by having a small `__eh_frame`
section and lacking upstream's empty `__mod_term_func`; it has **not** been run
on macOS hardware yet and has no code signature (same as upstream's release
binary). Prefer the canonical `macos-15-intel` artifact once runners are
available.

### Canonical macOS build

```sh
gh workflow run native-build.yml -R aezrie/AirPort-RTW --ref main
gh run list -R aezrie/AirPort-RTW --workflow native-build.yml --limit 1
gh run watch <run-id> -R aezrie/AirPort-RTW
gh run download <run-id> -R aezrie/AirPort-RTW -n AirPortRTW-1.3.1 -D ./artifact
```

## Verify on macOS

```sh
ioreg -r -c AirPortRTW -l | grep DriverBuild      # expect 1.3.1 for the baseline
system_profiler SPAirPortDataType
```

If Wi-Fi does not appear, confirm the PCI ID is `10ec:c821`, check `Kernel ->
Add` order, the `IOSkywalkFamily` block, and that only one Wi-Fi driver is
loaded (`kmutil showloaded | grep -iE 'AirPortRTW|IOSkywalk|IO80211'`).

## Fork health watchdog

This fork also carries an association watchdog that detects TX-ring stalls,
prolonged RX silence and silent TX blackholes, then restarts the radio through
the normal power-off/power-on path and asks CoreWiFi to reconnect. See
[WATCHDOG.md](WATCHDOG.md) for thresholds, gates, cooldowns and IORegistry
diagnostics (`WATCHDOG_*`). It is sampled inside the existing five-second
diagnostics tick and does not add boot arguments.
