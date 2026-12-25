#pragma once

#include <string>

#include "config_store.hpp"
#include "esp_http_client.h"
#include "offline_queue.hpp"

enum class SendStatus : uint8_t {
    OK = 0,
    RETRYABLE_ERROR = 1,
    PERMANENT_ERROR = 2
};

struct HttpResult {
    int status = -1;
    std::string body;
};

class ApiClient {
public:
    void ensureSntpStarted();
    bool isTimeSynced() const;
    std::string getUtcIsoTimestamp() const;

    bool hasToken() const { return !accessToken_.empty(); }
    void clearToken() { accessToken_.clear(); }

    bool login(const DeviceConfig& cfg);
    bool ensureAuth(const DeviceConfig& cfg);
    bool fetchProtocolLimits(const DeviceConfig& cfg, ProtocolLimits& outLimits);
    bool lookupProductByQr(const DeviceConfig& cfg, const std::string& qrCode);

    SendStatus sendMeasurement(
        const DeviceConfig& cfg,
        const QueuedMeasurement& item,
        int& outMeasurementId,
        bool& outWithinLimits
    );
    SendStatus signMeasurement(
        const DeviceConfig& cfg,
        int protocolId,
        int measurementId
    );

private:
    std::string accessToken_;
    bool sntpStarted_ = false;

    static std::string urlEncode(const std::string& input);
    static std::string buildUrl(const std::string& baseUrl, const std::string& path);
    static esp_err_t httpEventHandler(esp_http_client_event_t* evt);

    HttpResult sendRequest(
        const DeviceConfig& cfg,
        esp_http_client_method_t method,
        const std::string& path,
        const std::string& payload,
        const char* contentType,
        bool includeAuth
    );
};
