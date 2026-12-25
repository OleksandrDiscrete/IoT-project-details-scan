#pragma once

#include <cstdint>
#include <string>

#include "api_client.hpp"
#include "config_store.hpp"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "math_processor.hpp"
#include "offline_queue.hpp"
#include "sensor_hal.hpp"

enum class NetCmdType : uint8_t {
    LOGIN = 0,
    FETCH_LIMITS = 1,
    QR_LOOKUP = 2,
    SEND_MEAS = 3,
    SIGN_MEAS = 4,
    FLUSH_QUEUE = 5,
    RECONNECT_WIFI = 6,
};

struct NetCommand {
    NetCmdType type = NetCmdType::LOGIN;
    int protocolId = 0;
    int measurementId = -1;
    char text[96]{};
    QueuedMeasurement meas{};
};

class AppController {
public:
    void init();
    void startTasks();

    bool applySetting(const std::string& key, const std::string& val);
    void executeCommand(const std::string& cmdLine);
    void triggerSignAction(const char* source);
    void startTestSequence();
    void stopTestSequence();
    void printStatus();
    std::string buildTelemetryJson();

    void handleWifiEvent(int32_t eventId, bool isIpEvent);

private:
    SemaphoreHandle_t mutex_ = nullptr;
    QueueHandle_t netQueue_ = nullptr;

    ConfigStore store_;
    DeviceConfig cfg_;
    ProtocolLimits limits_;
    SensorHal sensors_;
    MathProcessor math_;
    OfflineQueue queue_;
    ApiClient api_;

    ProcessedSample lastSample_{};
    bool hasSample_ = false;

    int lastUploadedMeasId_ = -1;
    int lastUploadedProtoId_ = -1;
    bool lastUploadedSigned_ = false;
    int pendingSignProtoId_ = -1;
    int pendingSignMeasId_ = -1;

    uint32_t blueLedUntilMs_ = 0;
    volatile bool wifiConnected_ = false;
    volatile bool wifiNeedConnect_ = true;

    void enqueueNetCmd(const NetCommand& cmd);
    void applyWifiConfigAndConnect();
    void drainOfflineQueue(uint8_t maxItems);
    void processNetCommand(const NetCommand& cmd);

    static uint32_t nowMs();
    static void sensorTaskEntry(void* arg);
    static void networkTaskEntry(void* arg);
    void sensorTaskLoop();
    void networkTaskLoop();
};
