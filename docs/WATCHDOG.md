# Association watchdog (aezrie fork)

The fork adds an optional-in-effect, always-on health monitor for a live STA
association. It is a conservative **radio-bounce backstop** for driver/firmware
stalls that upstream AirPort-RTW 1.3.1 otherwise leaves until a reboot. It does
not replace fixes for specific protocol failures (for example the 5 GHz TCP
stall in upstream issue #6, where data RX keeps advancing).

## When it runs

The monitor is sampled by `diagnosticsTimerFired` once every five seconds, on
the controller workloop, inside the `_diagnosticsInHardware` fence. A sample is
eligible only when all of these hold:

- the driver is not shutting down and no power transition or DMA stop is active
  (`roamingActionsAllowed()`);
- `_pmPowerState == kRTW88PowerStateOn` and the backend reports `isPowered()`;
- the STA is associated (`staAssociatedForAWDL()`);
- AWDL off-channel, scan blocking and roam-scan are idle.

Any ineligible sample clears the evidence and restarts the link-up grace
period. A recovery itself resets evidence, so thresholds only start counting
again after CoreWiFi re-associates.

## Triggers

All thresholds are milliseconds; durations use the monotonic
`mach_absolute_time()` millisecond clock.

| Reason | Condition | Default |
| --- | --- | --- |
| `tx-stall` | BE ring has fewer than 96 free slots (`be_avail < 96`), a TX gate is engaged or descriptors remain posted, and `be_reclaimed` makes no progress across samples | 15 s |
| `rx-silence` | `receivedFrameCount()` does not advance while associated (beacons and all other RX counted) | 60 s |
| `tx-no-delivery` | TX frames are submitted (`tx_submitted` rises), RX frames still arrive, but no received Ethernet data frame is delivered (`dataRxDelivered()` flat) | 60 s, at least 8 TX frames, and an idle gap of 20 s ends the episode |

No trigger fires during the first 30 s after eligibility starts (or after a
recovery's new association). Priority is `tx-stall`, then `rx-silence`, then
`tx-no-delivery`.

Note: if data RX is still advancing while only TCP payloads fail (upstream
issue #6), `tx-no-delivery` cannot fire because `dataRxDelivered()` is rising.
That failure needs rate-control/protocol work, not a radio bounce.

## Recovery

When a trigger fires, the controller re-checks every gate on the workloop and
then:

1. calls `RTW88IEEE80211::cmdPowerOff()` (sends a reason-8 deauth and stops the
   Realtek core);
2. calls `RTW88IEEE80211::cmdPowerOn()` (restarts the core and restores the
   interface);
3. on success clears TX-stall and scan/association latches, publishes a
   reason-8 link-down (`postSTALinkChanged`), posts
   `APPLE80211_M_POWER_CHANGED`, services the output queue asynchronously and
   calls `kickGatedOutput()` so CoreWiFi owns reconnection exactly like the
   wake path.

If power-off or power-on fails, no link/power notifications are fabricated,
the failure is counted, and the radio is left for the next attempt. The old
association is gone either way; the monitor counts either outcome.

## Cooldown and backoff

- Initial cooldown after any attempt: 60 s.
- Each consecutive attempt doubles the backoff up to 600 s.
- Further triggers during cooldown are counted as suppressed (one increment per
  continuous suppression episode) and never touch the radio.
- After 120 s of continuous eligibility with no trigger and an expired
  cooldown, the consecutive-attempt streak and backoff reset.

## Diagnostics

`ioreg -r -c AirPortRTW -l` exposes the state for field reports:

- `RX_DATA_DELIVERED`, `TX_BE_POSTED`, `TX_BE_RECLAIMED`, `TX_BE_AVAIL`
- `WATCHDOG_ELIGIBLE`, `WATCHDOG_ELIGIBLE_AGE_MS`
- `WATCHDOG_TX_STALL_AGE_MS`, `WATCHDOG_RX_SILENCE_AGE_MS`,
  `WATCHDOG_TX_NO_DELIVERY_AGE_MS`, `WATCHDOG_TX_NO_DELIVERY_FRAMES`
- `WATCHDOG_ATTEMPTS`, `WATCHDOG_RECOVERIES`, `WATCHDOG_FAILURES`,
  `WATCHDOG_SUPPRESSED`
- `WATCHDOG_LAST_REASON`, `WATCHDOG_LAST_RESULT`,
  `WATCHDOG_SUPPRESSED_REASON`, `WATCHDOG_LAST_DECISION`
- `WATCHDOG_LAST_ATTEMPT_MS`, `WATCHDOG_LAST_SUCCESS_MS`,
  `WATCHDOG_LAST_FAILURE_MS`, `WATCHDOG_COOLDOWN_MS`, `WATCHDOG_BACKOFF_MS`,
  `WATCHDOG_CONSECUTIVE_ATTEMPTS`
- `WATCHDOG_POWER_OFF_RESULT`, `WATCHDOG_POWER_ON_RESULT`
- `WATCHDOG_DIAGNOSTICS` (one-line summary)

Kernel log lines start with `rtw88: WATCHDOG trigger ...` and
`rtw88: WATCHDOG recovery ...`. Recovery is also visible in the diagnostic log
ring before/around the `ROAM_DIAGNOSTICS` trace entries.

## Host tests

`tests/check_watchdog.py` unit-tests the pure C++17 `RTW88Watchdog::Monitor`
header (thresholds, grace, ring-reclaim reset, counter wrap, cooldown,
backoff, suppression, ineligible reset) and extracts
`AirPortRTW::serviceWatchdog()` into a mock controller to assert the gate
checks, power-off/power-on ordering, CoreWiFi notifications, failure paths and
diagnostic property names.
