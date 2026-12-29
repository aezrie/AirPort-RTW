#!/usr/bin/env python3
"""Exercise the conservative association watchdog and controller recovery gates."""
import os, subprocess, tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
controller = (root / 'src/kext/AirPortRTW.cpp').read_text()
header = (root / 'src/kext/AirPortRTW.hpp').read_text()
backend_header = (root / 'src/kext/RTW88IEEE80211.hpp').read_text()

def method(source, signature):
    start = source.index(signature)
    pos = source.index('{', start)
    depth, end = 1, pos + 1
    while depth:
        if source[end] == '{': depth += 1
        elif source[end] == '}': depth -= 1
        end += 1
    return source[start:end] + '\n'

# Integration contract: sampled on the workloop inside the diagnostics fence,
# only while associated/powered with PM and off-channel work excluded, and
# recovered through power-off -> power-on -> link/power notifications.
assert '#include "RTW88Watchdog.hpp"' in header
assert 'RTW88Watchdog::Monitor _watchdog;' in header
assert 'bool serviceWatchdog(const RTW88Watchdog::Observation &observation);' in header
assert 'void publishWatchdogDiagnostics(uint64_t nowMs);' in header
assert '_watchdog = RTW88Watchdog::Monitor();' in controller
assert 'uint32_t dataRxDelivered() const' in backend_header
timer = controller[controller.index('void AirPortRTW::diagnosticsTimerFired('):
                   controller.index('bool AirPortRTW::scheduleBtmControl(')]
assert timer.index('_diagnosticsInHardware, true') < timer.index('serviceWatchdog(observation)') < timer.index('_diagnosticsInHardware, false')
assert 'self->roamingActionsAllowed()' in timer
assert '_pmPowerState == kRTW88PowerStateOn' in timer
assert 'backend->isPowered()' in timer and 'backend->staAssociatedForAWDL()' in timer
assert '!backend->staTxBlockedByAWDL()' in timer and '!backend->staTxBlockedByScan()' in timer
assert '!backend->roamScanActive()' in timer
assert '_watchdog.observeIneligible()' in timer
assert 'RX_DATA_DELIVERED' in timer and 'dataRxDelivered()' in timer
service = method(controller, 'bool AirPortRTW::serviceWatchdog(')
assert service.index('roamingActionsAllowed()') < service.index('cmdPowerOff()') < service.index('cmdPowerOn()')
assert service.index('cmdPowerOn()') < service.index('postSTALinkChanged(false, 8)') < service.index('APPLE80211_M_POWER_CHANGED')
assert '_pmPowerState == kRTW88PowerStateOn' in service and '_ieee80211->isPowered()' in service
assert '_ieee80211->staAssociatedForAWDL()' in service
assert '!_ieee80211->staTxBlockedByAWDL()' in service and '!_ieee80211->staTxBlockedByScan()' in service
assert '!_ieee80211->roamScanActive()' in service
assert '_txStalled, false' in service and 'noteRecoveryResult(nowMs, recovered)' in service
assert 'IOBasicOutputQueue::kServiceAsync' in service and 'kickGatedOutput()' in service
assert service.index('noteRecoveryResult(nowMs, recovered)') > service.index('cmdPowerOff()')
publish = method(controller, 'void AirPortRTW::publishRoamDiagnostics(')
assert 'publishWatchdogDiagnostics(nowMs)' in publish
assert publish.index('publishWatchdogDiagnostics(nowMs)') < publish.index('_ieee80211->copyRoamDiagnostics(')
for key in ('WATCHDOG_RECOVERIES', 'WATCHDOG_FAILURES', 'WATCHDOG_SUPPRESSED',
            'WATCHDOG_LAST_REASON', 'WATCHDOG_LAST_RESULT', 'WATCHDOG_COOLDOWN_MS',
            'WATCHDOG_BACKOFF_MS', 'WATCHDOG_POWER_OFF_RESULT', 'WATCHDOG_POWER_ON_RESULT',
            'WATCHDOG_DIAGNOSTICS', 'WATCHDOG_LAST_DECISION'):
    assert '"' + key + '"' in controller, key

monitor_test = r'''
#include "RTW88Watchdog.hpp"
#include <cassert>
#include <cstdio>
using namespace RTW88Watchdog;

static Observation obs(uint64_t nowMs) {
    Observation o;
    o.nowMs = nowMs;
    o.eligible = true;
    o.beAvail = 255;
    return o;
}

int main() {
    // Ineligible links (radio off, scan, PM) never arm or trigger.
    {
        Monitor m;
        Observation o = obs(0); o.eligible = false;
        for (uint64_t t = 0; t <= 120000; t += 5000) {
            o.nowMs = t;
            assert(m.sample(o) == None);
        }
        Status s = m.status(120000);
        assert(!s.eligible && s.attempts == 0 && s.rxSilenceAgeMs == 0 && s.txStallAgeMs == 0);
    }

    // TX stall requires grace, a low BE ring and zero reclaim progress.
    {
        Monitor w;
        uint64_t rec = 100;
        Observation x = obs(1000);
        x.bePosted = 200; x.beReclaimed = rec; x.beAvail = 200;
        assert(w.sample(x) == None);
        // A stale txStalled flag with free ring slots is not a stall.
        for (uint64_t t = 6000; t <= 46000; t += 5000) {
            x.nowMs = t; x.txStalled = true; x.beAvail = 200; x.beReclaimed = rec;
            assert(w.sample(x) == None);
        }
        // Reclaims advancing each tick keep the stall window reset at low avail.
        for (uint64_t t = 51000; t <= 91000; t += 5000) {
            x.nowMs = t; x.txStalled = true; x.beAvail = 40; x.beReclaimed = ++rec;
            x.rxFrames += 10; x.rxData += 1;
            assert(w.sample(x) == None);
        }
        assert(w.status(91000).eligible && w.status(91000).txStallAgeMs == 0);
        // Reclaims then stop: the 15 s stall window runs from the last
        // progress sample and triggers even though RX is still alive.
        for (uint64_t t = 96000; t <= 101000; t += 5000) {
            x.nowMs = t; x.txStalled = true; x.beAvail = 40; x.beReclaimed = rec;
            x.rxFrames += 10; x.rxData += 1;
            assert(w.sample(x) == None);
        }
        x.nowMs = 106000;
        x.rxFrames += 10; x.rxData += 1;
        assert(w.sample(x) == RecoverTxStall);
        Status s = w.status(106000);
        assert(s.attempts == 1 && s.lastReason == RecoverTxStall && s.lastResult == ResultPending);
        assert(s.backoffMs == CooldownInitialMs && s.cooldownMs == CooldownInitialMs);
        assert(!s.eligible);
    }

    // Link-up grace holds back a stall observed immediately after association.
    {
        Monitor w;
        Observation x = obs(0);
        x.txStalled = true; x.beAvail = 40; x.bePosted = 10; x.beReclaimed = 0;
        assert(w.sample(x) == None);
        for (uint64_t t = 5000; t <= 25000; t += 5000) {
            x.nowMs = t;
            assert(w.sample(x) == None);
        }
        x.nowMs = 30000;
        assert(w.sample(x) == RecoverTxStall);
    }

    // Beacons/frames stopping while associated triggers RX silence at 60 s.
    {
        Monitor w;
        Observation x = obs(0);
        x.rxFrames = 100; x.rxData = 50; x.txSubmitted = 10;
        assert(w.sample(x) == None);
        for (uint64_t t = 5000; t <= 55000; t += 5000) {
            x.nowMs = t; x.rxFrames = 100 + t / 5000; x.rxData = 50 + t / 5000; x.txSubmitted = 10 + t / 5000;
            assert(w.sample(x) == None);
        }
        for (uint64_t t = 60000; t < 115000; t += 5000) {
            x.nowMs = t;
            assert(w.sample(x) == None);
        }
        x.nowMs = 115000;
        assert(w.sample(x) == RecoverRxSilence);
        assert(w.status(115000).lastReason == RecoverRxSilence);
    }

    // Silent TX blackhole: TX submitted, frames still arriving, zero data RX.
    {
        Monitor w;
        Observation x = obs(0);
        x.rxFrames = 1000; x.rxData = 100; x.txSubmitted = 10;
        assert(w.sample(x) == None);
        for (uint64_t t = 5000; t < 65000; t += 5000) {
            x.nowMs = t; x.rxFrames += 20; x.txSubmitted += 2;
            assert(w.sample(x) == None);
        }
        x.nowMs = 65000; x.rxFrames += 20; x.txSubmitted += 2;
        assert(w.sample(x) == RecoverTxNoDelivery);
        Status s = w.status(65000);
        assert(s.lastReason == RecoverTxNoDelivery && !s.eligible && s.txNoDeliveryFrames == 0);
    }

    // Delivered data RX ends the blackhole episode before it can trigger.
    {
        Monitor w;
        Observation x = obs(0);
        x.rxFrames = 1000; x.rxData = 100; x.txSubmitted = 10;
        assert(w.sample(x) == None);
        for (uint64_t t = 5000; t <= 200000; t += 5000) {
            x.nowMs = t; x.rxFrames += 20; x.rxData += 1; x.txSubmitted += 4;
            assert(w.sample(x) == None);
        }
    }

    // A 20 s TX quiet gap resets the episode, and 8 submitted frames are required.
    {
        Monitor w;
        Observation x = obs(0);
        x.rxFrames = 1000; x.rxData = 100; x.txSubmitted = 10;
        assert(w.sample(x) == None);
        x.nowMs = 5000; x.rxFrames += 20; x.txSubmitted += 2;
        assert(w.sample(x) == None);
        for (uint64_t t = 10000; t <= 30000; t += 5000) {
            x.nowMs = t; x.rxFrames += 20;
            assert(w.sample(x) == None);
        }
        for (uint64_t t = 35000; t < 95000; t += 5000) {
            x.nowMs = t; x.rxFrames += 20; x.txSubmitted += 2;
            assert(w.sample(x) == None);
        }
        x.nowMs = 95000; x.rxFrames += 20; x.txSubmitted += 2;
        assert(w.sample(x) == RecoverTxNoDelivery);
    }
    {
        Monitor w;
        Observation x = obs(0);
        x.rxFrames = 1000; x.rxData = 100; x.txSubmitted = 10;
        assert(w.sample(x) == None);
        for (uint64_t t = 5000; t <= 95000; t += 5000) {
            x.nowMs = t; x.rxFrames += 20;
            if ((t - 5000) % 15000 == 0) x.txSubmitted += 1;
            assert(w.sample(x) == None);
        }
        x.nowMs = 105000; x.rxFrames += 20;
        assert(w.sample(x) == None);
        x.nowMs = 110000; x.rxFrames += 20; x.txSubmitted += 1;
        assert(w.sample(x) == RecoverTxNoDelivery);
    }

    // A diagnostics counter reset at scan start is activity, not 4 billion frames.
    {
        Monitor w;
        Observation x = obs(0);
        x.rxFrames = 5000; x.rxData = 100;
        assert(w.sample(x) == None);
        x.nowMs = 5000; x.rxFrames = 10;
        assert(w.sample(x) == None);
        for (uint64_t t = 10000; t <= 120000; t += 5000) {
            x.nowMs = t; x.rxFrames += 10;
            assert(w.sample(x) == None);
        }
        assert(w.status(120000).rxSilenceAgeMs == 0);
    }

    // Cooldown, exponential backoff, one suppression count per episode, and
    // healthy-period backoff reset.
    {
        Monitor w;
        Observation x = obs(0);
        x.rxFrames = 100; x.rxData = 50; x.txSubmitted = 10;
        assert(w.sample(x) == None);
        for (uint64_t t = 5000; t < 30000; t += 5000) {
            x.nowMs = t; x.txStalled = true; x.beAvail = 40; x.bePosted = 10; x.beReclaimed = 7;
            assert(w.sample(x) == None);
        }
        x.nowMs = 30000;
        assert(w.sample(x) == RecoverTxStall);
        w.noteRecoveryResult(30000, true);
        Status s = w.status(30000);
        assert(s.recoveries == 1 && s.consecutiveAttempts == 1 && s.backoffMs == 60000 && s.cooldownMs == 60000);
        for (uint64_t t = 35000; t < 65000; t += 5000) {
            x.nowMs = t;
            assert(w.sample(x) == None);
        }
        x.nowMs = 65000;
        assert(w.sample(x) == Suppressed);
        s = w.status(65000);
        assert(s.suppressed == 1 && s.suppressedReason == RecoverTxStall && s.cooldownMs == 25000);
        for (uint64_t t = 70000; t < 90000; t += 5000) {
            x.nowMs = t;
            assert(w.sample(x) == Suppressed);
        }
        s = w.status(85000);
        assert(s.suppressed == 1 && s.attempts == 1);
        x.nowMs = 90000;
        assert(w.sample(x) == RecoverTxStall);
        s = w.status(90000);
        assert(s.attempts == 2 && s.consecutiveAttempts == 2 && s.backoffMs == 120000 && s.cooldownMs == 120000 && s.suppressed == 1);
        w.noteRecoveryResult(90000, false);
        s = w.status(90000);
        assert(s.failures == 1 && s.lastResult == ResultFailure);
        for (uint64_t t = 95000; t <= 210000; t += 5000) {
            x.nowMs = t; x.txStalled = false; x.beAvail = 255; x.bePosted = 7; x.beReclaimed = 7;
            x.rxFrames += 1; x.rxData += 1;
            assert(w.sample(x) == None);
        }
        assert(w.status(210000).consecutiveAttempts == 2);
        x.nowMs = 215000; x.rxFrames += 1; x.rxData += 1;
        assert(w.sample(x) == None);
        s = w.status(215000);
        assert(s.consecutiveAttempts == 0 && s.backoffMs == 0 && s.cooldownMs == 0);
    }

    // Any ineligible sample (scan, AWDL hop, PM) restarts the grace window.
    {
        Monitor w;
        Observation x = obs(0);
        x.rxFrames = 10; x.rxData = 10;
        assert(w.sample(x) == None);
        for (uint64_t t = 5000; t <= 55000; t += 5000) {
            x.nowMs = t;
            assert(w.sample(x) == None);
        }
        x.nowMs = 60000; x.eligible = false;
        assert(w.sample(x) == None);
        x.rxFrames = 100; x.rxData = 100; x.eligible = true;
        x.nowMs = 65000;
        assert(w.sample(x) == None);
        assert(w.status(65000).eligible && w.status(65000).rxSilenceAgeMs == 0);
        for (uint64_t t = 70000; t < 125000; t += 5000) {
            x.nowMs = t;
            assert(w.sample(x) == None);
        }
        x.nowMs = 125000;
        assert(w.sample(x) == RecoverRxSilence);
    }

    puts("PASS: watchdog grace, TX stall/reclaim, RX silence, TX blackhole, counter reset, cooldown/backoff and ineligible reset");
    return 0;
}
'''

controller_test = r'''
#include "RTW88Watchdog.hpp"
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <map>
#include <string>
#include <vector>
using IOReturn = int;
constexpr IOReturn kIOReturnSuccess = 0, kIOReturnBusy = 1, kIOReturnNotReady = 2;
constexpr unsigned long kRTW88PowerStateOn = 1;
constexpr unsigned APPLE80211_M_POWER_CHANGED = 0x99;
template <class... T> void IOLog(const char *, T...) {}

struct Queue {
    std::vector<std::string> *log = nullptr;
    int services = 0;
    void service(int) { ++services; log->push_back("queue-service"); }
};
struct IOBasicOutputQueue { static constexpr int kServiceAsync = 1; };
using IOOutputQueue = Queue;

struct Netif {
    std::vector<std::string> *log = nullptr;
    void postMessage(unsigned msg) { assert(msg == APPLE80211_M_POWER_CHANGED); log->push_back("power-changed"); }
};

struct Backend {
    std::vector<std::string> *log = nullptr;
    bool powered = true, associated = true, awdl = false, scan = false, roamScan = false;
    IOReturn offResult = kIOReturnSuccess, onResult = kIOReturnSuccess;
    unsigned offs = 0, ons = 0;
    bool isPowered() { return powered; }
    bool staAssociatedForAWDL() { return associated; }
    bool staTxBlockedByAWDL() { return awdl; }
    bool staTxBlockedByScan() { return scan; }
    bool roamScanActive() { return roamScan; }
    IOReturn cmdPowerOff() {
        ++offs; log->push_back("power-off");
        if (offResult == kIOReturnSuccess) { powered = false; associated = false; }
        return offResult;
    }
    IOReturn cmdPowerOn() {
        ++ons; log->push_back("power-on");
        if (onResult == kIOReturnSuccess) powered = true;
        return onResult;
    }
};

struct AirPortRTW {
    RTW88Watchdog::Monitor _watchdog;
    Backend *_ieee80211 = nullptr;
    Netif *_netif = nullptr;
    Queue queue;
    bool _shutdown = false, _pmTransition = false, _dmaStopped = false;
    volatile bool _txStalled = false;
    bool _assocDoneReported = true, _rsnHandshakeReported = true, _scanInProgress = true;
    unsigned long _pmPowerState = kRTW88PowerStateOn;
    unsigned _scanCursor = 9, kicks = 0;
    std::vector<std::string> *log = nullptr;
    std::map<std::string, std::string> props;
    bool roamingActionsAllowed() { return !_shutdown && !_pmTransition && !_dmaStopped; }
    void postSTALinkChanged(bool up, unsigned reason) {
        assert(!up && reason == 8);
        log->push_back("link-down");
    }
    void kickGatedOutput() { ++kicks; log->push_back("kick"); }
    Queue *getOutputQueue() { return &queue; }
    void setProperty(const char *key, const char *value) { props[key] = value; }
    void setProperty(const char *key, uint64_t value, unsigned) { props[key] = std::to_string(value); }
    bool serviceWatchdog(const RTW88Watchdog::Observation &observation);
};
'''

controller_cases = r'''
static RTW88Watchdog::Observation obs(uint64_t nowMs, bool stalled = false) {
    RTW88Watchdog::Observation o;
    o.nowMs = nowMs; o.eligible = true;
    o.rxFrames = 100; o.rxData = 50; o.txSubmitted = 10;
    o.beAvail = stalled ? 40 : 255;
    o.bePosted = stalled ? 10 : 0;
    o.beReclaimed = stalled ? 7 : 0;
    o.txStalled = stalled;
    return o;
}

struct Rig {
    AirPortRTW a;
    Backend b;
    Netif n;
    std::vector<std::string> log;
    Rig() {
        a._ieee80211 = &b;
        a._netif = &n;
        a.log = &log;
        b.log = &log;
        n.log = &log;
        a.queue.log = &log;
    }
};

// Prime the monitor, then drive a frozen low BE ring into the 30 s trigger.
static void primeStall(Rig &r, uint64_t &nextMs) {
    assert(!r.a.serviceWatchdog(obs(0)));
    for (uint64_t t = 5000; t < 30000; t += 5000)
        assert(!r.a.serviceWatchdog(obs(t, true)));
    nextMs = 30000;
}

static void expectNoRadioCalls(const Rig &r) {
    assert(r.log.empty() && r.b.offs == 0 && r.b.ons == 0 && r.a.kicks == 0 && r.a.queue.services == 0);
}

static void blockedCase(int kind) {
    Rig r;
    uint64_t t = 0;
    primeStall(r, t);
    if (kind == 0) r.b.associated = false;
    else if (kind == 1) r.b.awdl = true;
    else if (kind == 2) r.b.powered = false;
    else if (kind == 3) r.a._pmTransition = true;
    else if (kind == 4) r.a._shutdown = true;
    else if (kind == 5) r.b.roamScan = true;
    assert(!r.a.serviceWatchdog(obs(t, true)));
    expectNoRadioCalls(r);
    const auto s = r.a._watchdog.status(t);
    assert(s.attempts == 1 && s.failures == 1 && s.recoveries == 0 && s.lastResult == RTW88Watchdog::ResultFailure);
    assert(r.a.props.at("WATCHDOG_LAST_RESULT") == "failed");
    assert(r.a.props.at("WATCHDOG_LAST_DECISION") == "tx-stall");
    assert(r.a.props.at("WATCHDOG_POWER_OFF_RESULT") == "2");
    assert(r.a.props.at("WATCHDOG_POWER_ON_RESULT") == "2");
}

int main() {
    // Successful RX-silence recovery: restart then tell CoreWiFi, in order.
    {
        Rig r;
        r.a._txStalled = true;
        RTW88Watchdog::Observation o = obs(0);
        o.rxFrames = 0; o.rxData = 0; o.txSubmitted = 0;
        assert(!r.a.serviceWatchdog(o));
        for (uint64_t t = 5000; t < 60000; t += 5000) {
            o.nowMs = t;
            assert(!r.a.serviceWatchdog(o));
        }
        o.nowMs = 60000;
        assert(r.a.serviceWatchdog(o));
        const std::vector<std::string> expected = {
            "power-off", "power-on", "link-down", "power-changed", "queue-service", "kick"};
        assert(r.log == expected);
        assert(r.b.offs == 1 && r.b.ons == 1 && r.b.powered);
        assert(!r.a._txStalled && !r.a._assocDoneReported && !r.a._rsnHandshakeReported);
        assert(!r.a._scanInProgress && r.a._scanCursor == 0 && r.a.kicks == 1 && r.a.queue.services == 1);
        assert(r.a.props.at("WATCHDOG_LAST_DECISION") == "rx-silence");
        assert(r.a.props.at("WATCHDOG_LAST_RESULT") == "success");
        assert(r.a.props.at("WATCHDOG_POWER_OFF_RESULT") == "0");
        assert(r.a.props.at("WATCHDOG_POWER_ON_RESULT") == "0");
        const auto s = r.a._watchdog.status(60000);
        assert(s.attempts == 1 && s.recoveries == 1 && s.failures == 0);
        assert(s.lastReason == RTW88Watchdog::RecoverRxSilence && s.lastResult == RTW88Watchdog::ResultSuccess);
    }

    // Every gate is re-evaluated immediately before touching the radio.
    for (int kind = 0; kind < 6; ++kind) blockedCase(kind);

    // cmdPowerOff busy: never power on, never notify, count failure.
    {
        Rig r;
        uint64_t t = 0;
        primeStall(r, t);
        r.b.offResult = kIOReturnBusy;
        r.a._txStalled = true;
        assert(!r.a.serviceWatchdog(obs(t, true)));
        assert(r.b.offs == 1 && r.b.ons == 0 && r.log.size() == 1 && r.log[0] == "power-off");
        assert(r.b.powered && r.b.associated && r.a._txStalled);
        assert(r.a.props.at("WATCHDOG_POWER_OFF_RESULT") == "1");
        assert(r.a.props.at("WATCHDOG_POWER_ON_RESULT") == "2");
        assert(r.a._watchdog.status(t).failures == 1);
    }

    // cmdPowerOn failure: no link/power notifications, failure recorded.
    {
        Rig r;
        uint64_t t = 0;
        primeStall(r, t);
        r.b.onResult = kIOReturnNotReady;
        r.a._txStalled = true;
        assert(!r.a.serviceWatchdog(obs(t, true)));
        const std::vector<std::string> expected = {"power-off", "power-on"};
        assert(r.log == expected);
        assert(r.b.offs == 1 && r.b.ons == 1 && !r.b.powered && r.a._txStalled);
        assert(r.a.props.at("WATCHDOG_POWER_OFF_RESULT") == "0");
        assert(r.a.props.at("WATCHDOG_POWER_ON_RESULT") == "2");
        assert(r.a.props.at("WATCHDOG_LAST_RESULT") == "failed");
        assert(r.a._watchdog.status(t).failures == 1);
    }

    // Successful TX-stall recovery, then cooldown suppression and a second
    // attempt with doubled backoff once CoreWiFi has re-associated.
    {
        Rig r;
        uint64_t t = 0;
        primeStall(r, t);
        r.a._txStalled = true;
        assert(r.a.serviceWatchdog(obs(t, true)));
        const std::vector<std::string> expected = {
            "power-off", "power-on", "link-down", "power-changed", "queue-service", "kick"};
        assert(r.log == expected && !r.a._txStalled && r.a._scanCursor == 0);
        assert(r.a._watchdog.status(t).recoveries == 1);
        r.b.associated = true;  // CoreWiFi reassociates after the recovery.
        for (uint64_t u = 35000; u < 65000; u += 5000)
            assert(!r.a.serviceWatchdog(obs(u, true)));
        assert(r.a.serviceWatchdog(obs(65000, true)) == false); // suppressed
        assert(r.log == expected && r.b.offs == 1 && r.b.ons == 1);
        auto s = r.a._watchdog.status(65000);
        assert(s.attempts == 1 && s.suppressed == 1 && s.suppressedReason == RTW88Watchdog::RecoverTxStall);
        assert(s.cooldownMs == 25000 && s.backoffMs == 60000);
        for (uint64_t u = 70000; u < 90000; u += 5000)
            assert(!r.a.serviceWatchdog(obs(u, true)));
        assert(r.a._watchdog.status(85000).suppressed == 1 && r.b.offs == 1);
        // Suppression is not a failure and never touches the radio.
        assert(r.a._watchdog.status(85000).failures == 0 && r.log == expected);
        assert(r.a.serviceWatchdog(obs(90000, true)));
        s = r.a._watchdog.status(90000);
        assert(s.attempts == 2 && s.recoveries == 2 && s.failures == 0);
        assert(s.consecutiveAttempts == 2 && s.backoffMs == 120000 && s.cooldownMs == 120000 && s.suppressed == 1);
        assert(r.b.offs == 2 && r.b.ons == 2 && r.log.size() == expected.size() * 2);
    }

    // Ineligible observations never count attempts or touch the radio.
    {
        Rig r;
        RTW88Watchdog::Observation o = obs(0, true);
        o.eligible = false;
        for (uint64_t t = 0; t <= 120000; t += 5000) {
            o.nowMs = t;
            assert(!r.a.serviceWatchdog(o));
        }
        expectNoRadioCalls(r);
        assert(r.a._watchdog.status(120000).attempts == 0);
    }

    puts("PASS: controller recovery gates, power cycle ordering, CoreWiFi notifications, failure counters, cooldown suppression and backoff");
    return 0;
}
'''

with tempfile.TemporaryDirectory() as d:
    p = Path(d)
    (p / 'monitor.cpp').write_text(monitor_test)
    subprocess.run([os.environ.get('CXX', 'c++'), '-std=c++17', '-fsanitize=address,undefined', '-g',
                    '-I' + str(root / 'src/kext'), str(p / 'monitor.cpp'), '-o', str(p / 'monitor')], check=True)
    subprocess.run([str(p / 'monitor')], check=True, timeout=30,
                   env={**os.environ, 'ASAN_OPTIONS': 'detect_leaks=0'})

    service = method(controller, 'bool AirPortRTW::serviceWatchdog(')
    (p / 'controller.cpp').write_text(controller_test + service + controller_cases)
    subprocess.run([os.environ.get('CXX', 'c++'), '-std=c++17', '-fsanitize=address,undefined', '-g',
                    '-I' + str(root / 'src/kext'), str(p / 'controller.cpp'), '-o', str(p / 'controller')], check=True)
    subprocess.run([str(p / 'controller')], check=True, timeout=30,
                   env={**os.environ, 'ASAN_OPTIONS': 'detect_leaks=0'})

print('PASS: watchdog integration fence, gates, diagnostics and recovery ordering')
