# macOS Sequoia (15.x) notes — aezrie fork

This fork targets **macOS Sequoia 15.x on x86_64** (HP Laptop 17-cp0xxx, Realtek
RTL8821CE `10ec:c821`). It is based on JoMei9019-real/AirPort-RTW **1.3.1**
(GPL-2.0). The driver keeps the Ventura-era `IO80211FamilyLegacy` ABI, so on
Sequoia it runs on top of the same restored legacy Wi-Fi stack used by upstream
on Sonoma 14.4+/Sequoia/Tahoe.

> Status: build recipe documented and CI-built; **not yet hardware-tested on
> Sequoia** by this fork. Validate after macOS is installed.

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

The fork builds on GitHub's `macos-15-intel` runner through
`.github/workflows/native-build.yml` (upstream workflow) and produces
`AirPortRTW-1.3.1.zip` as a workflow artifact.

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
