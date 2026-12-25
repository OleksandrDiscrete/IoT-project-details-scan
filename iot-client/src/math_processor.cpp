#include "math_processor.hpp"

#include <cmath>

void MathProcessor::resetAll() {
    medHead_ = 0;
    medCount_ = 0;
    statHead_ = 0;
    statCount_ = 0;
    hasEma_ = false;
    emaTemp_ = 0.0f;
    emaCurr_ = 0.0f;
    hasLastTime_ = false;
    lastTimeMs_ = 0;
    energyJ_ = 0.0f;
    inAlarm_ = false;
}

const char* MathProcessor::alertLevelToStr(AlertLevel level) {
    switch (level) {
        case AlertLevel::NORMAL: return "NORMAL";
        case AlertLevel::PRE_ALERT: return "PRE_ALERT";
        case AlertLevel::ALARM: return "ALARM";
        default: return "UNKNOWN";
    }
}

const char* MathProcessor::testStateToStr(TestState state) {
    switch (state) {
        case TestState::IDLE: return "IDLE";
        case TestState::RUNNING: return "RUNNING";
        case TestState::PASSED: return "PASSED";
        case TestState::FAILED: return "FAILED";
        case TestState::ABORTED: return "ABORTED";
        default: return "UNKNOWN";
    }
}

ProtocolLimits MathProcessor::resolveActiveLimits(
    const DeviceConfig& cfg,
    const ProtocolLimits& serverLimits
) {
    if (cfg.useLocalLimits) {
        ProtocolLimits local;
        local.loaded = true;
        local.status = "local";
        local.hasMinTemp = true;
        local.minTempC = cfg.localMinTempC;
        local.hasMaxTemp = true;
        local.maxTempC = cfg.localMaxTempC;
        local.hasMinCurrent = true;
        local.minCurrentA = cfg.localMinCurrentA;
        local.hasMaxCurrent = true;
        local.maxCurrentA = cfg.localMaxCurrentA;
        return local;
    }
    return serverLimits;
}

float MathProcessor::computeMedian(const float* buf, uint8_t count) {
    if (count == 0) {
        return 0.0f;
    }
    float sorted[MEDIAN_WINDOW];
    for (uint8_t i = 0; i < count; ++i) {
        sorted[i] = buf[i];
    }
    for (uint8_t i = 1; i < count; ++i) {
        float key = sorted[i];
        int8_t j = static_cast<int8_t>(i) - 1;
        while (j >= 0 && sorted[j] > key) {
            sorted[j + 1] = sorted[j];
            --j;
        }
        sorted[j + 1] = key;
    }
    if (count % 2 == 1) {
        return sorted[count / 2];
    }
    return 0.5f * (sorted[(count / 2) - 1] + sorted[count / 2]);
}

float MathProcessor::computeStdDev(const float* buf, uint8_t count) {
    if (count < 2) {
        return 0.0f;
    }
    float sum = 0.0f;
    for (uint8_t i = 0; i < count; ++i) {
        sum += buf[i];
    }
    float mean = sum / static_cast<float>(count);
    float sq = 0.0f;
    for (uint8_t i = 0; i < count; ++i) {
        float d = buf[i] - mean;
        sq += d * d;
    }
    return std::sqrt(sq / static_cast<float>(count - 1));
}

float MathProcessor::computeTempSlopeCPerMin() const {
    if (statCount_ < 3) {
        return 0.0f;
    }
    uint8_t oldest = (statHead_ + STATS_WINDOW - statCount_) % STATS_WINDOW;
    uint32_t t0 = statTimesMs_[oldest];

    float sumX = 0.0f;
    float sumY = 0.0f;
    for (uint8_t i = 0; i < statCount_; ++i) {
        uint8_t idx = (oldest + i) % STATS_WINDOW;
        float x = static_cast<float>(static_cast<int32_t>(statTimesMs_[idx] - t0)) / 1000.0f;
        sumX += x;
        sumY += statTemp_[idx];
    }
    float meanX = sumX / static_cast<float>(statCount_);
    float meanY = sumY / static_cast<float>(statCount_);

    float num = 0.0f;
    float den = 0.0f;
    for (uint8_t i = 0; i < statCount_; ++i) {
        uint8_t idx = (oldest + i) % STATS_WINDOW;
        float x = static_cast<float>(static_cast<int32_t>(statTimesMs_[idx] - t0)) / 1000.0f;
        float dx = x - meanX;
        float dy = statTemp_[idx] - meanY;
        num += dx * dy;
        den += dx * dx;
    }
    if (den < 1e-6f) {
        return 0.0f;
    }
    return (num / den) * 60.0f;
}

ProcessedSample MathProcessor::update(
    float rawTempC,
    float rawCurrentA,
    uint32_t nowMs,
    const DeviceConfig& cfg,
    const ProtocolLimits& serverLimits
) {
    ProcessedSample out{};
    out.rawTempC = rawTempC;
    out.rawCurrentA = rawCurrentA;

    out.calibratedTempC = rawTempC + cfg.tempOffsetC;
    out.calibratedCurrentA = (rawCurrentA + cfg.currentOffsetA) * cfg.currentScale;

    medTemp_[medHead_] = out.calibratedTempC;
    medCurr_[medHead_] = out.calibratedCurrentA;
    medHead_ = (medHead_ + 1) % MEDIAN_WINDOW;
    if (medCount_ < MEDIAN_WINDOW) {
        ++medCount_;
    }
    out.medianTempC = computeMedian(medTemp_, medCount_);
    out.medianCurrentA = computeMedian(medCurr_, medCount_);

    float alpha = cfg.emaAlpha;
    if (!std::isfinite(alpha) || alpha < 0.01f) alpha = 0.01f;
    if (alpha > 1.0f) alpha = 1.0f;

    if (!hasEma_) {
        emaTemp_ = out.medianTempC;
        emaCurr_ = out.medianCurrentA;
        hasEma_ = true;
    } else {
        emaTemp_ = alpha * out.medianTempC + (1.0f - alpha) * emaTemp_;
        emaCurr_ = alpha * out.medianCurrentA + (1.0f - alpha) * emaCurr_;
    }
    out.emaTempC = emaTemp_;
    out.emaCurrentA = emaCurr_;

    statTemp_[statHead_] = emaTemp_;
    statCurr_[statHead_] = emaCurr_;
    statTimesMs_[statHead_] = nowMs;
    statHead_ = (statHead_ + 1) % STATS_WINDOW;
    if (statCount_ < STATS_WINDOW) {
        ++statCount_;
    }
    out.tempStdC = computeStdDev(statTemp_, statCount_);
    out.currentStdA = computeStdDev(statCurr_, statCount_);
    out.tempSlopeCPerMin = computeTempSlopeCPerMin();

    out.powerW = cfg.nominalVoltageV * emaCurr_;
    if (hasLastTime_) {
        float dtSec = static_cast<float>(nowMs - lastTimeMs_) / 1000.0f;
        if (dtSec > 0.0f && dtSec < 3600.0f) {
            energyJ_ += out.powerW * dtSec;
        }
    }
    hasLastTime_ = true;
    lastTimeMs_ = nowMs;
    out.energyJ = energyJ_;

    out.predictedTempC = emaTemp_ + out.tempSlopeCPerMin * (cfg.predictHorizonSec / 60.0f);

    ProtocolLimits limits = resolveActiveLimits(cfg, serverLimits);
    bool within = true;
    bool recovered = true;
    if (limits.loaded) {
        if (limits.hasMinTemp) {
            if (emaTemp_ < limits.minTempC) within = false;
            if (emaTemp_ < limits.minTempC + cfg.hysteresisTempC) recovered = false;
        }
        if (limits.hasMaxTemp) {
            if (emaTemp_ > limits.maxTempC) within = false;
            if (emaTemp_ > limits.maxTempC - cfg.hysteresisTempC) recovered = false;
        }
        if (limits.hasMinCurrent) {
            if (emaCurr_ < limits.minCurrentA) within = false;
            if (emaCurr_ < limits.minCurrentA + cfg.hysteresisCurrentA) recovered = false;
        }
        if (limits.hasMaxCurrent) {
            if (emaCurr_ > limits.maxCurrentA) within = false;
            if (emaCurr_ > limits.maxCurrentA - cfg.hysteresisCurrentA) recovered = false;
        }
        if (limits.hasMaxTemp && out.tempSlopeCPerMin > 0.5f && out.predictedTempC > limits.maxTempC) {
            out.overheatPredicted = true;
        }
    }
    out.withinLimits = within;

    if (!within) {
        inAlarm_ = true;
    } else if (inAlarm_ && recovered) {
        inAlarm_ = false;
    }

    if (inAlarm_) {
        out.alertLevel = AlertLevel::ALARM;
    } else if (out.overheatPredicted) {
        out.alertLevel = AlertLevel::PRE_ALERT;
    } else {
        out.alertLevel = AlertLevel::NORMAL;
    }
    return out;
}

bool MathProcessor::startTest(const DeviceConfig& cfg, uint32_t nowMs) {
    if (!std::isfinite(cfg.nominalVoltageV) || cfg.nominalVoltageV <= 0.0f || cfg.nominalVoltageV > 24.0f) {
        return false;
    }
    if (cfg.testCycles == 0) {
        return false;
    }
    test_ = TestStatus{};
    test_.state = TestState::RUNNING;
    test_.targetCycles = cfg.testCycles;
    test_.lastCycleMs = nowMs;
    return true;
}

void MathProcessor::stopTest() {
    if (test_.state == TestState::RUNNING) {
        test_.state = TestState::ABORTED;
    }
}

bool MathProcessor::stepTest(const ProcessedSample& sample, const DeviceConfig& cfg, uint32_t nowMs) {
    if (test_.state != TestState::RUNNING) {
        return false;
    }
    if (nowMs - test_.lastCycleMs < cfg.testIntervalMs) {
        return false;
    }
    test_.lastCycleMs = nowMs;
    ++test_.currentCycle;

    if (test_.currentCycle == 1) {
        test_.minTempSeenC = sample.emaTempC;
        test_.maxTempSeenC = sample.emaTempC;
        test_.maxCurrentSeenA = sample.emaCurrentA;
    } else {
        if (sample.emaTempC < test_.minTempSeenC) test_.minTempSeenC = sample.emaTempC;
        if (sample.emaTempC > test_.maxTempSeenC) test_.maxTempSeenC = sample.emaTempC;
        if (sample.emaCurrentA > test_.maxCurrentSeenA) test_.maxCurrentSeenA = sample.emaCurrentA;
    }

    if (sample.withinLimits) {
        ++test_.passedCycles;
    } else {
        ++test_.failedCycles;
    }

    if (test_.currentCycle >= test_.targetCycles) {
        test_.state = (test_.failedCycles == 0) ? TestState::PASSED : TestState::FAILED;
    }
    return true;
}
