#pragma once

#include <cstdint>
#include <string>

struct DeviceConfig {
    std::string wifiSsid;
    std::string wifiPassword;
    std::string apiBaseUrl;
    bool tlsInsecure = true;
    std::string authEmail;
    std::string authPassword;
    std::string deviceId;
    int protocolId = 2;

    uint32_t sampleIntervalMs = 2000;
    uint32_t uploadIntervalMs = 10000;
    float nominalVoltageV = 12.0f;

    float tempOffsetC = 0.0f;
    float currentOffsetA = 0.0f;
    float currentScale = 1.0f;

    float emaAlpha = 0.35f;
    float hysteresisTempC = 1.0f;
    float hysteresisCurrentA = 0.05f;
    float predictHorizonSec = 60.0f;

    bool useSimulatedSensors = false;
    bool bleEnabled = false;
    uint16_t maxQueueItems = 100;

    uint16_t testCycles = 5;
    uint32_t testIntervalMs = 4000;
    bool useLocalLimits = false;
    float localMinTempC = 15.0f;
    float localMaxTempC = 65.0f;
    float localMinCurrentA = 0.1f;
    float localMaxCurrentA = 2.0f;
};

struct ProtocolLimits {
    bool loaded = false;
    std::string status = "unknown";
    bool hasMinTemp = false;
    float minTempC = 0.0f;
    bool hasMaxTemp = false;
    float maxTempC = 0.0f;
    bool hasMinCurrent = false;
    float minCurrentA = 0.0f;
    bool hasMaxCurrent = false;
    float maxCurrentA = 0.0f;
};

class ConfigStore {
public:
    void initNvs();
    void setDefaults(DeviceConfig& cfg);
    void load(DeviceConfig& cfg);
    void save(const DeviceConfig& cfg);
    void loadLimits(ProtocolLimits& limits);
    void saveLimits(const ProtocolLimits& limits);
    void factoryReset(DeviceConfig& cfg, ProtocolLimits& limits);
};
