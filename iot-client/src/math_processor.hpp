#pragma once

#include <cstdint>

#include "config_store.hpp"

enum class AlertLevel : uint8_t {
    NORMAL = 0,
    PRE_ALERT = 1,
    ALARM = 2
};

enum class TestState : uint8_t {
    IDLE = 0,
    RUNNING = 1,
    PASSED = 2,
    FAILED = 3,
    ABORTED = 4
};

struct ProcessedSample {
    float rawTempC = 0.0f;
    float rawCurrentA = 0.0f;
    float calibratedTempC = 0.0f;
    float calibratedCurrentA = 0.0f;
    float medianTempC = 0.0f;
    float medianCurrentA = 0.0f;
    float emaTempC = 0.0f;
    float emaCurrentA = 0.0f;
    float powerW = 0.0f;
    float energyJ = 0.0f;
    float tempStdC = 0.0f;
    float currentStdA = 0.0f;
    float tempSlopeCPerMin = 0.0f;
    float predictedTempC = 0.0f;
    bool withinLimits = true;
    bool overheatPredicted = false;
    AlertLevel alertLevel = AlertLevel::NORMAL;
};

struct TestStatus {
    TestState state = TestState::IDLE;
    uint16_t currentCycle = 0;
    uint16_t targetCycles = 0;
    uint16_t passedCycles = 0;
    uint16_t failedCycles = 0;
    uint32_t lastCycleMs = 0;
    float minTempSeenC = 0.0f;
    float maxTempSeenC = 0.0f;
    float maxCurrentSeenA = 0.0f;
};

class MathProcessor {
public:
    static constexpr uint8_t MEDIAN_WINDOW = 5;
    static constexpr uint8_t STATS_WINDOW = 12;

    void resetAll();
    ProcessedSample update(
        float rawTempC,
        float rawCurrentA,
        uint32_t nowMs,
        const DeviceConfig& cfg,
        const ProtocolLimits& serverLimits
    );

    bool startTest(const DeviceConfig& cfg, uint32_t nowMs);
    void stopTest();
    bool stepTest(const ProcessedSample& sample, const DeviceConfig& cfg, uint32_t nowMs);

    const TestStatus& testStatus() const { return test_; }

    static const char* alertLevelToStr(AlertLevel level);
    static const char* testStateToStr(TestState state);

private:
    float medTemp_[MEDIAN_WINDOW]{};
    float medCurr_[MEDIAN_WINDOW]{};
    uint8_t medHead_ = 0;
    uint8_t medCount_ = 0;

    float statTemp_[STATS_WINDOW]{};
    float statCurr_[STATS_WINDOW]{};
    uint32_t statTimesMs_[STATS_WINDOW]{};
    uint8_t statHead_ = 0;
    uint8_t statCount_ = 0;

    bool hasEma_ = false;
    float emaTemp_ = 0.0f;
    float emaCurr_ = 0.0f;

    bool hasLastTime_ = false;
    uint32_t lastTimeMs_ = 0;
    float energyJ_ = 0.0f;
    bool inAlarm_ = false;

    TestStatus test_{};

    static float computeMedian(const float* buf, uint8_t count);
    static float computeStdDev(const float* buf, uint8_t count);
    static ProtocolLimits resolveActiveLimits(
        const DeviceConfig& cfg,
        const ProtocolLimits& serverLimits
    );
    float computeTempSlopeCPerMin() const;
};
