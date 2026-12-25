#include "api_client.hpp"

#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>

#include "cJSON.h"
#include "esp_crt_bundle.h"
#include "esp_log.h"
#include "esp_sntp.h"

static const char* TAG = "API";
static constexpr size_t MAX_HTTP_BODY_BYTES = 16384;

std::string ApiClient::urlEncode(const std::string& input) {
    static const char* hex = "0123456789ABCDEF";
    std::string out;
    out.reserve(input.size() * 2);
    for (unsigned char c : input) {
        bool safe = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                    (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.' || c == '~';
        if (safe) {
            out.push_back(static_cast<char>(c));
        } else {
            out.push_back('%');
            out.push_back(hex[(c >> 4) & 0x0F]);
            out.push_back(hex[c & 0x0F]);
        }
    }
    return out;
}

std::string ApiClient::buildUrl(const std::string& baseUrl, const std::string& path) {
    std::string base = baseUrl;
    while (!base.empty() && base.back() == '/') {
        base.pop_back();
    }
    return base + path;
}

void ApiClient::ensureSntpStarted() {
    if (sntpStarted_) {
        return;
    }
    esp_sntp_setoperatingmode(ESP_SNTP_OPMODE_POLL);
    esp_sntp_setservername(0, "pool.ntp.org");
    esp_sntp_setservername(1, "time.nist.gov");
    esp_sntp_init();
    sntpStarted_ = true;
    ESP_LOGI(TAG, "SNTP UTC sync started");
}

bool ApiClient::isTimeSynced() const {
    return std::time(nullptr) > 1700000000;
}

std::string ApiClient::getUtcIsoTimestamp() const {
    if (!isTimeSynced()) {
        return "";
    }
    std::time_t now = std::time(nullptr);
    struct tm tmUtc {};
    gmtime_r(&now, &tmUtc);
    char buf[25];
    std::strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%SZ", &tmUtc);
    return std::string(buf);
}

esp_err_t ApiClient::httpEventHandler(esp_http_client_event_t* evt) {
    if (evt->event_id == HTTP_EVENT_ON_DATA && evt->user_data && evt->data && evt->data_len > 0) {
        auto* body = static_cast<std::string*>(evt->user_data);
        if (body->size() < MAX_HTTP_BODY_BYTES) {
            size_t avail = MAX_HTTP_BODY_BYTES - body->size();
            size_t toCopy = (static_cast<size_t>(evt->data_len) < avail)
                                ? static_cast<size_t>(evt->data_len)
                                : avail;
            body->append(static_cast<const char*>(evt->data), toCopy);
        }
    }
    return ESP_OK;
}

HttpResult ApiClient::sendRequest(
    const DeviceConfig& cfg,
    esp_http_client_method_t method,
    const std::string& path,
    const std::string& payload,
    const char* contentType,
    bool includeAuth
) {
    HttpResult res;
    std::string url = buildUrl(cfg.apiBaseUrl, path);

    esp_http_client_config_t hcfg = {};
    hcfg.url = url.c_str();
    hcfg.method = method;
    hcfg.timeout_ms = 8000;
    hcfg.event_handler = &ApiClient::httpEventHandler;
    hcfg.user_data = &res.body;
    hcfg.buffer_size = 2048;
    hcfg.buffer_size_tx = 1024;

    if (url.rfind("https://", 0) == 0) {
        if (cfg.tlsInsecure) {
            hcfg.skip_cert_common_name_check = true;
        } else {
            hcfg.crt_bundle_attach = esp_crt_bundle_attach;
        }
    }

    esp_http_client_handle_t client = esp_http_client_init(&hcfg);
    if (!client) {
        res.status = -1;
        res.body = "esp_http_client_init failed";
        return res;
    }

    if (contentType && contentType[0] != '\0') {
        esp_http_client_set_header(client, "Content-Type", contentType);
    }
    if (includeAuth && !accessToken_.empty()) {
        std::string bearer = "Bearer " + accessToken_;
        esp_http_client_set_header(client, "Authorization", bearer.c_str());
    }
    if (method == HTTP_METHOD_POST) {
        esp_http_client_set_post_field(client, payload.c_str(), static_cast<int>(payload.size()));
    }

    esp_err_t err = esp_http_client_perform(client);
    if (err == ESP_OK) {
        res.status = esp_http_client_get_status_code(client);
    } else {
        res.status = -1;
        res.body = esp_err_to_name(err);
    }
    esp_http_client_cleanup(client);
    return res;
}

bool ApiClient::login(const DeviceConfig& cfg) {
    if (cfg.authEmail.empty() || cfg.authPassword.empty()) {
        ESP_LOGW(TAG, "Auth password not set. Run CLI: set pass <password>");
        return false;
    }
    std::string form = "username=" + urlEncode(cfg.authEmail) +
                       "&password=" + urlEncode(cfg.authPassword);
    HttpResult res = sendRequest(
        cfg,
        HTTP_METHOD_POST,
        "/api/v1/auth/login",
        form,
        "application/x-www-form-urlencoded",
        false
    );
    if (res.status != 200) {
        ESP_LOGE(TAG, "Login failed (%d): %s", res.status, res.body.c_str());
        accessToken_.clear();
        return false;
    }

    cJSON* root = cJSON_Parse(res.body.c_str());
    cJSON* tok = root ? cJSON_GetObjectItem(root, "access_token") : nullptr;
    if (!cJSON_IsString(tok)) {
        ESP_LOGE(TAG, "Invalid /auth/login response JSON");
        cJSON_Delete(root);
        accessToken_.clear();
        return false;
    }
    accessToken_ = tok->valuestring;
    cJSON_Delete(root);
    ESP_LOGI(TAG, "JWT token acquired");
    return true;
}

bool ApiClient::ensureAuth(const DeviceConfig& cfg) {
    return hasToken() || login(cfg);
}

bool ApiClient::fetchProtocolLimits(const DeviceConfig& cfg, ProtocolLimits& outLimits) {
    if (!ensureAuth(cfg)) {
        return false;
    }
    std::string path = "/api/v1/protocols/" + std::to_string(cfg.protocolId);
    HttpResult res = sendRequest(cfg, HTTP_METHOD_GET, path, "", nullptr, true);
    if (res.status == 401 && login(cfg)) {
        res = sendRequest(cfg, HTTP_METHOD_GET, path, "", nullptr, true);
    }
    if (res.status != 200) {
        ESP_LOGE(TAG, "Protocol #%d fetch failed (%d): %s",
                 cfg.protocolId, res.status, res.body.c_str());
        return false;
    }

    cJSON* root = cJSON_Parse(res.body.c_str());
    if (!root) {
        ESP_LOGE(TAG, "Protocol JSON parse failed");
        return false;
    }
    outLimits = ProtocolLimits{};
    outLimits.loaded = true;
    cJSON* st = cJSON_GetObjectItem(root, "status");
    outLimits.status = cJSON_IsString(st) ? st->valuestring : "unknown";

    cJSON* mint = cJSON_GetObjectItem(root, "min_temp_c");
    if (cJSON_IsNumber(mint)) {
        outLimits.hasMinTemp = true;
        outLimits.minTempC = static_cast<float>(mint->valuedouble);
    }
    cJSON* maxt = cJSON_GetObjectItem(root, "max_temp_c");
    if (cJSON_IsNumber(maxt)) {
        outLimits.hasMaxTemp = true;
        outLimits.maxTempC = static_cast<float>(maxt->valuedouble);
    }
    cJSON* mini = cJSON_GetObjectItem(root, "min_current_a");
    if (cJSON_IsNumber(mini)) {
        outLimits.hasMinCurrent = true;
        outLimits.minCurrentA = static_cast<float>(mini->valuedouble);
    }
    cJSON* maxi = cJSON_GetObjectItem(root, "max_current_a");
    if (cJSON_IsNumber(maxi)) {
        outLimits.hasMaxCurrent = true;
        outLimits.maxCurrentA = static_cast<float>(maxi->valuedouble);
    }
    cJSON_Delete(root);

    ESP_LOGI(TAG, "Protocol #%d status=%s T=[%s..%s] C I=[%s..%s] A",
             cfg.protocolId,
             outLimits.status.c_str(),
             outLimits.hasMinTemp ? "set" : "-",
             outLimits.hasMaxTemp ? "set" : "-",
             outLimits.hasMinCurrent ? "set" : "-",
             outLimits.hasMaxCurrent ? "set" : "-");
    if (outLimits.status != "draft" && outLimits.status != "in_progress" && outLimits.status != "returned") {
        ESP_LOGW(TAG, "Protocol status '%s' is locked (measurements return HTTP 409)",
                 outLimits.status.c_str());
    }
    return true;
}

bool ApiClient::lookupProductByQr(const DeviceConfig& cfg, const std::string& qrCode) {
    if (!ensureAuth(cfg)) {
        return false;
    }
    std::string path = "/api/v1/products/by-qr/" + urlEncode(qrCode);
    HttpResult res = sendRequest(cfg, HTTP_METHOD_GET, path, "", nullptr, true);
    if (res.status == 401 && login(cfg)) {
        res = sendRequest(cfg, HTTP_METHOD_GET, path, "", nullptr, true);
    }
    if (res.status != 200) {
        ESP_LOGW(TAG, "QR '%s' lookup failed (%d): %s",
                 qrCode.c_str(), res.status, res.body.c_str());
        return false;
    }

    cJSON* prod = cJSON_Parse(res.body.c_str());
    if (!prod) return false;
    cJSON* pidItem = cJSON_GetObjectItem(prod, "id");
    cJSON* nameItem = cJSON_GetObjectItem(prod, "name");
    cJSON* snItem = cJSON_GetObjectItem(prod, "serial_number");
    int prodId = cJSON_IsNumber(pidItem) ? pidItem->valueint : 0;
    ESP_LOGI(TAG, "QR Product #%d: %s (S/N: %s)",
             prodId,
             cJSON_IsString(nameItem) ? nameItem->valuestring : "",
             cJSON_IsString(snItem) ? snItem->valuestring : "");
    cJSON_Delete(prod);

    HttpResult pr = sendRequest(
        cfg,
        HTTP_METHOD_GET,
        "/api/v1/protocols/?product_id=" + std::to_string(prodId),
        "",
        nullptr,
        true
    );
    if (pr.status == 200) {
        cJSON* arr = cJSON_Parse(pr.body.c_str());
        if (cJSON_IsArray(arr)) {
            cJSON* el = nullptr;
            cJSON_ArrayForEach(el, arr) {
                cJSON* id = cJSON_GetObjectItem(el, "id");
                cJSON* title = cJSON_GetObjectItem(el, "title");
                cJSON* status = cJSON_GetObjectItem(el, "status");
                ESP_LOGI(TAG, "  -> Protocol #%d: %s [status=%s]",
                         cJSON_IsNumber(id) ? id->valueint : 0,
                         cJSON_IsString(title) ? title->valuestring : "",
                         cJSON_IsString(status) ? status->valuestring : "");
            }
            ESP_LOGI(TAG, "  Use: set proto <id>");
        }
        cJSON_Delete(arr);
    }
    return true;
}

SendStatus ApiClient::sendMeasurement(
    const DeviceConfig& cfg,
    const QueuedMeasurement& item,
    int& outMeasurementId,
    bool& outWithinLimits
) {
    if (!ensureAuth(cfg)) {
        return SendStatus::RETRYABLE_ERROR;
    }

    cJSON* root = cJSON_CreateObject();
    if (!root) return SendStatus::RETRYABLE_ERROR;
    cJSON_AddStringToObject(root, "device_id", item.deviceId.c_str());
    float t = std::isfinite(item.temperatureC) ? std::round(item.temperatureC * 100.0f) / 100.0f : 0.0f;
    float i = std::isfinite(item.currentA) ? std::round(item.currentA * 1000.0f) / 1000.0f : 0.0f;
    cJSON_AddNumberToObject(root, "temperature_c", t);
    cJSON_AddNumberToObject(root, "current_a", i);
    if (!item.measuredAtUtc.empty()) {
        cJSON_AddStringToObject(root, "measured_at", item.measuredAtUtc.c_str());
    }
    char* bodyCStr = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    if (!bodyCStr) return SendStatus::RETRYABLE_ERROR;
    std::string payload(bodyCStr);
    cJSON_free(bodyCStr);

    std::string path = "/api/v1/protocols/" + std::to_string(item.protocolId) + "/measurements";
    HttpResult res = sendRequest(cfg, HTTP_METHOD_POST, path, payload, "application/json", true);
    if (res.status == 401 && login(cfg)) {
        res = sendRequest(cfg, HTTP_METHOD_POST, path, payload, "application/json", true);
    }

    if (res.status == 200 || res.status == 201) {
        cJSON* resp = cJSON_Parse(res.body.c_str());
        if (resp) {
            cJSON* id = cJSON_GetObjectItem(resp, "id");
            cJSON* lim = cJSON_GetObjectItem(resp, "is_within_limits");
            outMeasurementId = cJSON_IsNumber(id) ? id->valueint : -1;
            outWithinLimits = cJSON_IsBool(lim) ? cJSON_IsTrue(lim) : true;
            cJSON_Delete(resp);
        }
        return SendStatus::OK;
    }

    if (res.status == 400 || res.status == 403 || res.status == 404 ||
        res.status == 409 || res.status == 422) {
        ESP_LOGE(TAG, "Permanent HTTP %d on measurement POST: %s",
                 res.status, res.body.c_str());
        return SendStatus::PERMANENT_ERROR;
    }
    ESP_LOGW(TAG, "Retryable HTTP %d on measurement POST: %s",
             res.status, res.body.c_str());
    return SendStatus::RETRYABLE_ERROR;
}

SendStatus ApiClient::signMeasurement(
    const DeviceConfig& cfg,
    int protocolId,
    int measurementId
) {
    if (!ensureAuth(cfg)) {
        return SendStatus::RETRYABLE_ERROR;
    }
    std::string path = "/api/v1/protocols/" + std::to_string(protocolId) +
                       "/measurements/" + std::to_string(measurementId) + "/sign";
    HttpResult res = sendRequest(cfg, HTTP_METHOD_POST, path, "", nullptr, true);
    if (res.status == 401 && login(cfg)) {
        res = sendRequest(cfg, HTTP_METHOD_POST, path, "", nullptr, true);
    }
    if (res.status == 200 || res.status == 201) {
        ESP_LOGI(TAG, "Measurement #%d SIGNED on server (BR-3)", measurementId);
        return SendStatus::OK;
    }
    if (res.status == 400 || res.status == 403 || res.status == 404 ||
        res.status == 409 || res.status == 422) {
        ESP_LOGW(TAG, "Permanent HTTP %d signing #%d: %s",
                 res.status, measurementId, res.body.c_str());
        return SendStatus::PERMANENT_ERROR;
    }
    ESP_LOGW(TAG, "Retryable HTTP %d signing #%d: %s",
             res.status, measurementId, res.body.c_str());
    return SendStatus::RETRYABLE_ERROR;
}
