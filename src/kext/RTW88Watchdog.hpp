/* SPDX-License-Identifier: GPL-2.0 OR BSD-3-Clause */
/* Host-testable health monitor for a live STA association.
 *
 * The controller samples this once per five-second diagnostics tick, on the
 * IO80211 workloop.  It is deliberately conservative: recovery restarts the
 * radio and costs an association, so a trigger needs sustained evidence, a
 * fresh link-up grace period and an expired cooldown/backoff.  All durations
 * are milliseconds. */
#pragma once
#include <stdint.h>

namespace RTW88Watchdog {

constexpr uint64_t LinkGraceMs             = 30000;
constexpr uint64_t TxStallMs               = 15000;
constexpr uint64_t RxSilenceMs             = 60000;
constexpr uint64_t TxNoDeliveryMs          = 60000;
constexpr uint32_t TxNoDeliveryMinFrames   = 8;
constexpr uint64_t TxNoDeliveryIdleResetMs = 20000;
constexpr uint64_t CooldownInitialMs       = 60000;
constexpr uint64_t CooldownMaxMs           = 600000;
constexpr uint64_t HealthyResetMs          = 120000;
constexpr uint32_t RingStallAvail          = 96;

enum Decision : unsigned {
    None = 0,
    Suppressed,
    RecoverTxStall,
    RecoverRxSilence,
    RecoverTxNoDelivery
};

enum Result : unsigned {
    ResultNone = 0,
    ResultSuccess,
    ResultFailure,
    ResultPending
};

inline bool isRecovery(Decision decision) {
    return decision >= RecoverTxStall && decision <= RecoverTxNoDelivery;
}

inline const char *reasonName(Decision decision) {
    switch (decision) {
    case RecoverTxStall: return "tx-stall";
    case RecoverRxSilence: return "rx-silence";
    case RecoverTxNoDelivery: return "tx-no-delivery";
    case Suppressed: return "suppressed";
    default: return "none";
    }
}

inline const char *resultName(Result result) {
    switch (result) {
    case ResultSuccess: return "success";
    case ResultFailure: return "failed";
    case ResultPending: return "pending";
    default: return "none";
    }
}

inline uint32_t diff32(uint32_t now, uint32_t before) {
    return uint32_t(now - before);
}

inline uint64_t elapsed(uint64_t now, uint64_t since) {
    return now >= since ? now - since : 0;
}

struct Observation {
    uint64_t nowMs = 0;
    bool eligible = false;
    bool txStalled = false;
    uint32_t beAvail = 0;
    uint32_t txSubmitted = 0;
    uint32_t rxFrames = 0;
    uint32_t rxData = 0;
    uint64_t bePosted = 0;
    uint64_t beReclaimed = 0;
};

struct Status {
    bool eligible = false;
    uint64_t eligibleAgeMs = 0;
    uint64_t txStallAgeMs = 0;
    uint64_t rxSilenceAgeMs = 0;
    uint64_t txNoDeliveryAgeMs = 0;
    uint32_t txNoDeliveryFrames = 0;
    uint64_t attempts = 0;
    uint64_t recoveries = 0;
    uint64_t failures = 0;
    uint64_t suppressed = 0;
    uint64_t lastAttemptMs = 0;
    uint64_t lastSuccessMs = 0;
    uint64_t lastFailureMs = 0;
    uint64_t cooldownMs = 0;
    uint64_t backoffMs = 0;
    unsigned consecutiveAttempts = 0;
    Decision lastReason = None;
    Result lastResult = ResultNone;
    Decision suppressedReason = None;
};

struct Monitor {
    bool _eligible = false;
    bool _primed = false;
    uint64_t _eligibleSince = 0;
    uint64_t _lastRxMs = 0;
    bool _stallActive = false;
    uint64_t _stallSince = 0;
    uint64_t _stallRefReclaimed = 0;
    bool _noDeliveryActive = false;
    uint64_t _noDeliverySince = 0;
    uint64_t _lastTxActivityMs = 0;
    uint64_t _noDeliveryTx = 0;
    uint64_t _noDeliveryRx = 0;
    uint32_t _lastRxFrames = 0;
    uint32_t _lastRxData = 0;
    uint32_t _lastTxSubmitted = 0;

    uint64_t _attempts = 0;
    uint64_t _recoveries = 0;
    uint64_t _failures = 0;
    uint64_t _suppressed = 0;
    uint64_t _lastAttemptMs = 0;
    uint64_t _lastSuccessMs = 0;
    uint64_t _lastFailureMs = 0;
    uint64_t _cooldownUntilMs = 0;
    uint64_t _backoffMs = 0;
    unsigned _consecutiveAttempts = 0;
    Decision _lastReason = None;
    Decision _lastSuppressedReason = None;
    Result _lastResult = ResultNone;
    bool _suppressionActive = false;

    void resetEvidence() {
        _eligible = false;
        _primed = false;
        _eligibleSince = 0;
        _lastRxMs = 0;
        _stallActive = false;
        _stallSince = 0;
        _stallRefReclaimed = 0;
        _noDeliveryActive = false;
        _noDeliverySince = 0;
        _lastTxActivityMs = 0;
        _noDeliveryTx = 0;
        _noDeliveryRx = 0;
        _lastRxFrames = 0;
        _lastRxData = 0;
        _lastTxSubmitted = 0;
    }

    void observeIneligible() {
        resetEvidence();
        _suppressionActive = false;
    }

    Decision sample(const Observation &o) {
        if (!o.eligible) {
            observeIneligible();
            return None;
        }
        if (!_eligible || !_primed) {
            resetEvidence();
            _eligible = true;
            _primed = true;
            _eligibleSince = o.nowMs;
            _lastRxMs = o.nowMs;
            _lastRxFrames = o.rxFrames;
            _lastRxData = o.rxData;
            _lastTxSubmitted = o.txSubmitted;
            _stallRefReclaimed = o.beReclaimed;
            return None;
        }

        const uint32_t dRx = diff32(o.rxFrames, _lastRxFrames);
        const uint32_t dData = diff32(o.rxData, _lastRxData);
        const uint32_t dTx = diff32(o.txSubmitted, _lastTxSubmitted);
        _lastRxFrames = o.rxFrames;
        _lastRxData = o.rxData;
        _lastTxSubmitted = o.txSubmitted;

        if (dRx) _lastRxMs = o.nowMs;

        /* A stalled gate only counts while the BE ring is actually low on
         * free slots and never reclaims.  Healthy heavy traffic or an idle
         * post-reset ring must not look stuck. */
        const bool stallEvidence =
            o.beAvail < RingStallAvail &&
            (o.txStalled || o.bePosted > o.beReclaimed);
        if (stallEvidence) {
            if (!_stallActive || o.beReclaimed != _stallRefReclaimed) {
                _stallActive = true;
                _stallSince = o.nowMs;
                _stallRefReclaimed = o.beReclaimed;
            }
        } else {
            _stallActive = false;
            _stallSince = 0;
            _stallRefReclaimed = o.beReclaimed;
        }

        /* Silent TX blackhole: outbound frames are accepted, beacons/frames
         * still arrive, but no received data frame has been delivered since
         * the episode began.  Any delivered data frame, or an idle gap,
         * ends the episode. */
        if (dData) {
            _noDeliveryActive = false;
            _noDeliverySince = 0;
            _lastTxActivityMs = 0;
            _noDeliveryTx = 0;
            _noDeliveryRx = 0;
        } else {
            if (_noDeliveryActive &&
                elapsed(o.nowMs, _lastTxActivityMs) >= TxNoDeliveryIdleResetMs) {
                _noDeliveryActive = false;
                _noDeliverySince = 0;
                _lastTxActivityMs = 0;
                _noDeliveryTx = 0;
                _noDeliveryRx = 0;
            }
            if (dTx) {
                if (!_noDeliveryActive) {
                    _noDeliveryActive = true;
                    _noDeliverySince = o.nowMs;
                    _noDeliveryTx = 0;
                    _noDeliveryRx = 0;
                }
                _noDeliveryTx += dTx;
                _lastTxActivityMs = o.nowMs;
            }
            if (_noDeliveryActive) _noDeliveryRx += dRx;
        }

        const uint64_t eligibleAge = elapsed(o.nowMs, _eligibleSince);
        const uint64_t stallAge = _stallActive ? elapsed(o.nowMs, _stallSince) : 0;
        const uint64_t silenceAge = elapsed(o.nowMs, _lastRxMs);
        const uint64_t noDeliveryAge =
            _noDeliveryActive ? elapsed(o.nowMs, _noDeliverySince) : 0;

        Decision candidate = None;
        if (eligibleAge >= LinkGraceMs) {
            if (stallAge >= TxStallMs)
                candidate = RecoverTxStall;
            else if (silenceAge >= RxSilenceMs)
                candidate = RecoverRxSilence;
            else if (noDeliveryAge >= TxNoDeliveryMs &&
                     _noDeliveryTx >= TxNoDeliveryMinFrames &&
                     _noDeliveryRx > 0)
                candidate = RecoverTxNoDelivery;
        }

        if (candidate == None) {
            if (o.nowMs >= _cooldownUntilMs) {
                _suppressionActive = false;
                if (_lastAttemptMs &&
                    elapsed(o.nowMs, _lastAttemptMs) >= HealthyResetMs &&
                    eligibleAge >= HealthyResetMs) {
                    _consecutiveAttempts = 0;
                    _backoffMs = 0;
                }
            }
            return None;
        }

        if (o.nowMs < _cooldownUntilMs) {
            if (!_suppressionActive) {
                ++_suppressed;
                _lastSuppressedReason = candidate;
                _suppressionActive = true;
            }
            return Suppressed;
        }

        _suppressionActive = false;
        ++_attempts;
        _lastReason = candidate;
        _lastAttemptMs = o.nowMs;
        _lastResult = ResultPending;
        ++_consecutiveAttempts;

        uint64_t delay = CooldownInitialMs;
        for (unsigned i = 1; i < _consecutiveAttempts && delay < CooldownMaxMs; ++i) {
            if (delay > CooldownMaxMs / 2) {
                delay = CooldownMaxMs;
                break;
            }
            delay *= 2;
        }
        if (delay > CooldownMaxMs) delay = CooldownMaxMs;
        _backoffMs = delay;
        _cooldownUntilMs = o.nowMs + delay;

        /* Recovery restarts the radio and association.  Require fresh link
         * evidence and a full grace period after the next association. */
        resetEvidence();
        return candidate;
    }

    void noteRecoveryResult(uint64_t nowMs, bool success) {
        _lastResult = success ? ResultSuccess : ResultFailure;
        if (success) {
            ++_recoveries;
            _lastSuccessMs = nowMs;
        } else {
            ++_failures;
            _lastFailureMs = nowMs;
        }
    }

    Status status(uint64_t nowMs) const {
        Status s;
        s.eligible = _eligible;
        s.eligibleAgeMs = _eligible ? elapsed(nowMs, _eligibleSince) : 0;
        s.txStallAgeMs = _stallActive ? elapsed(nowMs, _stallSince) : 0;
        s.rxSilenceAgeMs = _eligible ? elapsed(nowMs, _lastRxMs) : 0;
        s.txNoDeliveryAgeMs = _noDeliveryActive ? elapsed(nowMs, _noDeliverySince) : 0;
        s.txNoDeliveryFrames = uint32_t(_noDeliveryTx);
        s.attempts = _attempts;
        s.recoveries = _recoveries;
        s.failures = _failures;
        s.suppressed = _suppressed;
        s.lastAttemptMs = _lastAttemptMs;
        s.lastSuccessMs = _lastSuccessMs;
        s.lastFailureMs = _lastFailureMs;
        s.cooldownMs = nowMs < _cooldownUntilMs ? _cooldownUntilMs - nowMs : 0;
        s.backoffMs = _backoffMs;
        s.consecutiveAttempts = _consecutiveAttempts;
        s.lastReason = _lastReason;
        s.lastResult = _lastResult;
        s.suppressedReason = _lastSuppressedReason;
        return s;
    }
};

} // namespace RTW88Watchdog
