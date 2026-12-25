#include "app_controller.hpp"
#include <memory>
#include <new>

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "ble_service.hpp"
#include "cli_handler.hpp"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_wifi.h"

static const char* TAG = "APP";
static AppController* g_app = nullptr;

static void wifiEventHandler(void*, esp_event_base_t base, int32_t id, void*) {
    if (!g_app) return;
    if (base == WIFI_EVENT) {
        g_app->handleWifiEvent(id, false);
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        g_app->handleWifiEvent(id, true);
    }
}

namespace {

std::string toLower(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return s;
}

std::string trim(const std::string& s) {
    size_t start = 0;
    while (start < s.size() && std::isspace(static_cast<unsigned char>(s[start]))) ++start;
    size_t end = s.size();
    while (end > start && std::isspace(static_cast<unsigned char>(s[end - 1]))) --end;
    return s.substr(start, end - start);
}

bool parseBoolStr(const std::string& raw, bool& out) {
    std::string v = toLower(trim(raw));
    if (v == "1" || v == "true" || v == "yes" || v == "on") {
        out = true;
        return true;
    }
    if (v == "0" || v == "false" || v == "no" || v == "off") {
        out = false;
        return true;
    }
    return false;
}

bool parseFloatStr(const std::string& raw, float& out) {
    char* end = nullptr;
    float v = std::strtof(raw.c_str(), &end);
    if (end == raw.c_str() || !std::isfinite(v)) return false;
    out = v;
    return true;
}

bool parseLongStr(const std::string& raw, long& out) {
    char* end = nullptr;
    long v = std::strtol(raw.c_str(), &end, 10);
    if (end == raw.c_str()) return false;
    out = v;
    return true;
}

}  // namespace

uint32_t AppController::nowMs() {
    return static_cast<uint32_t>(esp_timer_get_time() / 1000ULL);
}

void AppController::init() {
    g_app = this;
    mutex_ = xSemaphoreCreateMutex();
    netQueue_ = xQueueCreate(16, sizeof(NetCommand*));

    store_.initNvs();
    store_.load(cfg_);
    store_.loadLimits(limits_);

    sensors_.init();
    if (!queue_.init()) {
        ESP_LOGE(TAG, "Offline queue SPIFFS init failed");
    } else {
        ESP_LOGI(TAG, "Offline queue ready (%u items)", static_cast<unsigned>(queue_.count()));
    }

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();

    wifi_init_config_t wic = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&wic));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &wifiEventHandler, nullptr));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &wifiEventHandler, nullptr));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_start());

    if (cfg_.bleEnabled) {
        bleServiceStart(this);
    } else {
        ESP_LOGI(TAG, "BLE disabled (Wokwi-safe mode). On hardware: set ble 1 && reboot");
    }
}

void AppController::startTasks() {
    xTaskCreate(&AppController::sensorTaskEntry, "sensor_task", 4096, this, 5, nullptr);
    xTaskCreate(&AppController::networkTaskEntry, "network_task", 10240, this, 4, nullptr);
    cliTaskStart(this);
}

void AppController::handleWifiEvent(int32_t eventId, bool isIpEvent) {
    if (isIpEvent) {
        wifiConnected_ = true;
        wifiNeedConnect_ = false;
        ESP_LOGI(TAG, "Wi-Fi connected with IP");
        NetCommand loginCmd{};
        loginCmd.type = NetCmdType::LOGIN;
        enqueueNetCmd(loginCmd);
        NetCommand limCmd{};
        limCmd.type = NetCmdType::FETCH_LIMITS;
        enqueueNetCmd(limCmd);
        NetCommand flushCmd{};
        flushCmd.type = NetCmdType::FLUSH_QUEUE;
        enqueueNetCmd(flushCmd);
        return;
    }
    if (eventId == WIFI_EVENT_STA_START) {
        wifiNeedConnect_ = true;
    } else if (eventId == WIFI_EVENT_STA_DISCONNECTED) {
        wifiConnected_ = false;
        wifiNeedConnect_ = true;
        ESP_LOGW(TAG, "Wi-Fi disconnected");
    }
}

void AppController::enqueueNetCmd(const NetCommand& cmd) {
    if (!netQueue_) return;
    NetCommand* copy = new (std::nothrow) NetCommand(cmd);
    if (!copy) {
        ESP_LOGE(TAG, "Out of memory allocating NetCommand");
        return;
    }
    if (xQueueSend(netQueue_, &copy, pdMS_TO_TICKS(50)) != pdTRUE) {
        delete copy;
        ESP_LOGW(TAG, "Network command queue full, dropping cmd=%u",
                 static_cast<unsigned>(cmd.type));
    }
}


void AppController::applyWifiConfigAndConnect() {
    DeviceConfig cfgCopy;
    xSemaphoreTake(mutex_, portMAX_DELAY);
    cfgCopy = cfg_;
    xSemaphoreGive(mutex_);

    if (cfgCopy.wifiSsid.empty()) return;

    wifi_config_t wcfg = {};
    std::strncpy(reinterpret_cast<char*>(wcfg.sta.ssid), cfgCopy.wifiSsid.c_str(), sizeof(wcfg.sta.ssid) - 1);
    std::strncpy(reinterpret_cast<char*>(wcfg.sta.password), cfgCopy.wifiPassword.c_str(), sizeof(wcfg.sta.password) - 1);
    wcfg.sta.threshold.authmode = cfgCopy.wifiPassword.empty() ? WIFI_AUTH_OPEN : WIFI_AUTH_WPA2_PSK;

    ESP_LOGI(TAG, "Connecting Wi-Fi SSID='%s'...", cfgCopy.wifiSsid.c_str());
    esp_wifi_disconnect();
    esp_wifi_set_config(WIFI_IF_STA, &wcfg);
    esp_wifi_connect();
}

void AppController::triggerSignAction(const char* source) {
    bool sendServerSign = false;
    int protoId = 0;
    int measId = -1;
    QueuedMeasurement offlineItem{};
    bool enqueueOffline = false;
    uint16_t maxQueue = 100;

    xSemaphoreTake(mutex_, portMAX_DELAY);
    blueLedUntilMs_ = nowMs() + 1200;
    maxQueue = cfg_.maxQueueItems;

    if (lastUploadedMeasId_ > 0 && !lastUploadedSigned_ && lastUploadedProtoId_ == cfg_.protocolId) {
        sendServerSign = true;
        protoId = lastUploadedProtoId_;
        measId = lastUploadedMeasId_;
        pendingSignProtoId_ = protoId;
        pendingSignMeasId_ = measId;
    } else if (hasSample_) {
        offlineItem.protocolId = cfg_.protocolId;
        offlineItem.deviceId = cfg_.deviceId;
        offlineItem.temperatureC = lastSample_.emaTempC;
        offlineItem.currentA = lastSample_.emaCurrentA;
        offlineItem.measuredAtUtc = api_.getUtcIsoTimestamp();
        offlineItem.signAfterUpload = true;
        enqueueOffline = true;
    }
    xSemaphoreGive(mutex_);

    ESP_LOGI(TAG, "Sign triggered by %s", source);
    if (sendServerSign) {
        NetCommand cmd{};
        cmd.type = NetCmdType::SIGN_MEAS;
        cmd.protocolId = protoId;
        cmd.measurementId = measId;
        enqueueNetCmd(cmd);
    } else if (enqueueOffline) {
        if (wifiConnected_) {
            NetCommand cmd{};
            cmd.type = NetCmdType::SEND_MEAS;
            cmd.meas = offlineItem;
            enqueueNetCmd(cmd);
        } else {
            queue_.enqueue(offlineItem, maxQueue);
            ESP_LOGI(TAG, "Offline signed sample queued (%u items)", static_cast<unsigned>(queue_.count()));
        }
    } else {
        ESP_LOGW(TAG, "No sample available yet to sign");
    }
}

void AppController::startTestSequence() {
    xSemaphoreTake(mutex_, portMAX_DELAY);
    bool ok = math_.startTest(cfg_, nowMs());
    uint16_t cycles = cfg_.testCycles;
    uint32_t interval = cfg_.testIntervalMs;
    float vNom = cfg_.nominalVoltageV;
    xSemaphoreGive(mutex_);

    if (!ok) {
        ESP_LOGE(TAG, "Cannot start test: voltage %.2f V must be in (0..24] V DC and cycles > 0", vNom);
        return;
    }
    ESP_LOGI(TAG, "Low-voltage test STARTED: %u cycles, interval=%u ms, V_nom=%.2f V",
             cycles, static_cast<unsigned>(interval), vNom);
}

void AppController::stopTestSequence() {
    xSemaphoreTake(mutex_, portMAX_DELAY);
    math_.stopTest();
    xSemaphoreGive(mutex_);
    ESP_LOGI(TAG, "Test STOPPED");
}

bool AppController::applySetting(const std::string& rawKey, const std::string& rawVal) {
    std::string key = toLower(trim(rawKey));
    std::string val = trim(rawVal);

    bool needWifi = false;
    bool needLogin = false;
    bool needLimits = false;
    bool bVal = false;
    float fVal = 0.0f;
    long lVal = 0;

    xSemaphoreTake(mutex_, portMAX_DELAY);
    bool ok = true;

    if (key == "ssid") {
        cfg_.wifiSsid = val;
        needWifi = true;
    } else if (key == "wpass") {
        cfg_.wifiPassword = (val == "none") ? "" : val;
        needWifi = true;
    } else if (key == "url") {
        cfg_.apiBaseUrl = val;
        api_.clearToken();
        needLogin = true;
    } else if (key == "tls_insec" && parseBoolStr(val, bVal)) {
        cfg_.tlsInsecure = bVal;
    } else if (key == "email") {
        cfg_.authEmail = val;
        api_.clearToken();
        needLogin = true;
    } else if (key == "pass") {
        cfg_.authPassword = val;
        api_.clearToken();
        needLogin = true;
    } else if (key == "dev") {
        cfg_.deviceId = val;
    } else if (key == "proto" && parseLongStr(val, lVal) && lVal > 0) {
        cfg_.protocolId = static_cast<int>(lVal);
        limits_ = ProtocolLimits{};
        lastUploadedMeasId_ = -1;
        lastUploadedSigned_ = false;
        math_.resetAll();
        needLimits = true;
    } else if (key == "smp_ms" && parseLongStr(val, lVal)) {
        cfg_.sampleIntervalMs = static_cast<uint32_t>(std::max(500L, lVal));
    } else if (key == "upl_ms" && parseLongStr(val, lVal)) {
        cfg_.uploadIntervalMs = static_cast<uint32_t>(std::max(1000L, lVal));
    } else if (key == "v_nom" && parseFloatStr(val, fVal)) {
        if (fVal <= 0.0f || fVal > 24.0f) {
            ESP_LOGW(TAG, "Safety limit: v_nom must be in (0..24] V DC");
            ok = false;
        } else {
            cfg_.nominalVoltageV = fVal;
        }
    } else if (key == "t_off" && parseFloatStr(val, fVal)) {
        cfg_.tempOffsetC = fVal;
    } else if (key == "i_off" && parseFloatStr(val, fVal)) {
        cfg_.currentOffsetA = fVal;
    } else if (key == "i_scale" && parseFloatStr(val, fVal) && fVal > 0.0f) {
        cfg_.currentScale = fVal;
    } else if (key == "ema_a" && parseFloatStr(val, fVal)) {
        cfg_.emaAlpha = std::clamp(fVal, 0.01f, 1.0f);
    } else if (key == "hyst_t" && parseFloatStr(val, fVal)) {
        cfg_.hysteresisTempC = std::max(0.0f, fVal);
    } else if (key == "hyst_i" && parseFloatStr(val, fVal)) {
        cfg_.hysteresisCurrentA = std::max(0.0f, fVal);
    } else if (key == "pred_s" && parseFloatStr(val, fVal)) {
        cfg_.predictHorizonSec = std::max(5.0f, fVal);
    } else if (key == "sim" && parseBoolStr(val, bVal)) {
        cfg_.useSimulatedSensors = bVal;
        math_.resetAll();
    } else if (key == "ble" && parseBoolStr(val, bVal)) {
        cfg_.bleEnabled = bVal;
        ESP_LOGI(TAG, "BLE flag saved (%s). Reboot device to apply.", bVal ? "ON" : "OFF");
    } else if (key == "q_max" && parseLongStr(val, lVal)) {
        cfg_.maxQueueItems = static_cast<uint16_t>(std::clamp(lVal, 5L, 500L));
    } else if (key == "test_cycles" && parseLongStr(val, lVal)) {
        cfg_.testCycles = static_cast<uint16_t>(std::clamp(lVal, 1L, 1000L));
    } else if (key == "test_int_ms" && parseLongStr(val, lVal)) {
        cfg_.testIntervalMs = static_cast<uint32_t>(std::max(1000L, lVal));
    } else if (key == "use_local_lim" && parseBoolStr(val, bVal)) {
        cfg_.useLocalLimits = bVal;
    } else if (key == "t_min" && parseFloatStr(val, fVal)) {
        cfg_.localMinTempC = fVal;
    } else if (key == "t_max" && parseFloatStr(val, fVal)) {
        cfg_.localMaxTempC = fVal;
    } else if (key == "i_min" && parseFloatStr(val, fVal)) {
        cfg_.localMinCurrentA = fVal;
    } else if (key == "i_max" && parseFloatStr(val, fVal)) {
        cfg_.localMaxCurrentA = fVal;
    } else {
        ok = false;
    }

    if (ok) {
        store_.save(cfg_);
    }
    xSemaphoreGive(mutex_);

    if (!ok) {
        ESP_LOGW(TAG, "Invalid setting or value: %s = %s", key.c_str(), val.c_str());
        return false;
    }
    ESP_LOGI(TAG, "Saved to NVS: %s", key.c_str());

    if (needWifi) {
        NetCommand c{};
        c.type = NetCmdType::RECONNECT_WIFI;
        enqueueNetCmd(c);
    }
    if (needLogin) {
        NetCommand c{};
        c.type = NetCmdType::LOGIN;
        enqueueNetCmd(c);
    }
    if (needLimits) {
        NetCommand c{};
        c.type = NetCmdType::FETCH_LIMITS;
        enqueueNetCmd(c);
    }
    return true;
}

void AppController::printStatus() {
    xSemaphoreTake(mutex_, portMAX_DELAY);
    DeviceConfig c = cfg_;
    ProtocolLimits l = limits_;
    TestStatus ts = math_.testStatus();
    bool hasTok = api_.hasToken();
    std::string utc = api_.isTimeSynced() ? api_.getUtcIsoTimestamp() : "not synced";
    int lastId = lastUploadedMeasId_;
    bool lastSigned = lastUploadedSigned_;
    xSemaphoreGive(mutex_);

    printf("\n--- ProofBase IoT Client (ESP-IDF) ---\n");
    printf("device_id:   %s\n", c.deviceId.c_str());
    printf("wifi:        ssid='%s' connected=%s\n", c.wifiSsid.c_str(), wifiConnected_ ? "YES" : "NO");
    printf("api_url:     %s (tls_insec=%d)\n", c.apiBaseUrl.c_str(), c.tlsInsecure ? 1 : 0);
    printf("auth:        email='%s' pass=%s token=%s\n",
           c.authEmail.c_str(), c.authPassword.empty() ? "(empty)" : "(set)", hasTok ? "OK" : "NONE");
    printf("ntp_utc:     %s\n", utc.c_str());
    printf("protocol_id: %d (loaded=%d, status=%s)\n", c.protocolId, l.loaded ? 1 : 0, l.status.c_str());
    printf("limits:      T=[%s%.1f..%s%.1f] C, I=[%s%.2f..%s%.2f] A (use_local=%d)\n",
           l.hasMinTemp ? "" : "(unset)", l.minTempC,
           l.hasMaxTemp ? "" : "(unset)", l.maxTempC,
           l.hasMinCurrent ? "" : "(unset)", l.minCurrentA,
           l.hasMaxCurrent ? "" : "(unset)", l.maxCurrentA,
           c.useLocalLimits ? 1 : 0);
    printf("intervals:   sample=%u ms, upload=%u ms\n",
           static_cast<unsigned>(c.sampleIntervalMs), static_cast<unsigned>(c.uploadIntervalMs));
    printf("calibration: v_nom=%.2f V, t_off=%.2f C, i_off=%.3f A, i_scale=%.3f\n",
           c.nominalVoltageV, c.tempOffsetC, c.currentOffsetA, c.currentScale);
    printf("math:        ema_a=%.2f, hyst_t=%.2f C, hyst_i=%.3f A, pred_s=%.0f s\n",
           c.emaAlpha, c.hysteresisTempC, c.hysteresisCurrentA, c.predictHorizonSec);
    printf("test:        state=%s cycle=%u/%u pass=%u fail=%u (target=%u, int=%u ms)\n",
           MathProcessor::testStateToStr(ts.state), ts.currentCycle, ts.targetCycles,
           ts.passedCycles, ts.failedCycles, c.testCycles, static_cast<unsigned>(c.testIntervalMs));
    printf("last_meas:   id=%d signed=%d | queue=%u/%u | sim=%d | ble=%d\n",
           lastId, lastSigned ? 1 : 0,
           static_cast<unsigned>(queue_.count()), c.maxQueueItems,
           c.useSimulatedSensors ? 1 : 0, c.bleEnabled ? 1 : 0);
    printf("--------------------------------------\n\n");
}

std::string AppController::buildTelemetryJson() {
    xSemaphoreTake(mutex_, portMAX_DELAY);
    ProcessedSample s = lastSample_;
    TestStatus ts = math_.testStatus();
    xSemaphoreGive(mutex_);

    char buf[192];
    std::snprintf(
        buf, sizeof(buf),
        "{\"t\":%.2f,\"i\":%.3f,\"p\":%.2f,\"st\":\"%s\",\"test\":\"%s\",\"cyc\":%u,\"tot\":%u,\"q\":%u}",
        s.emaTempC, s.emaCurrentA, s.powerW,
        MathProcessor::alertLevelToStr(s.alertLevel),
        MathProcessor::testStateToStr(ts.state),
        ts.currentCycle, ts.targetCycles,
        static_cast<unsigned>(queue_.count())
    );
    return std::string(buf);
}

void AppController::executeCommand(const std::string& rawCmd) {
    std::string cmd = trim(rawCmd);
    if (cmd.empty()) return;

    if (cmd == "help") {
        printf("\n=== ProofBase IoT CLI (ESP-IDF) ===\n");
        printf("  status                - стан системи, NVS, Wi-Fi, тесту та черги\n");
        printf("  set <key> <value>     - змінити параметр (NVS):\n");
        printf("    ssid wpass url tls_insec email pass dev proto smp_ms upl_ms\n");
        printf("    v_nom t_off i_off i_scale ema_a hyst_t hyst_i pred_s sim ble q_max\n");
        printf("    test_cycles test_int_ms use_local_lim t_min t_max i_min i_max\n");
        printf("  test start|stop|status- сценарій повторюваного тесту (<=24 V DC)\n");
        printf("  sign                  - підписати вимірювання (аналог кнопки GPIO32)\n");
        printf("  login                 - отримати JWT\n");
        printf("  limits                - завантажити допуски протоколу\n");
        printf("  qr <QR_CODE>          - пошук виробу та його протоколів\n");
        printf("  send                  - негайно надіслати поточне вимірювання\n");
        printf("  flush                 - вивантажити офлайн-чергу\n");
        printf("  qclear                - очистити офлайн-чергу\n");
        printf("  reset_energy          - скинути фільтри й лічильник енергії\n");
        printf("  factory               - скинути NVS до типових\n");
        printf("  reboot                - перезавантажити ESP32\n\n");
    } else if (cmd == "status") {
        printStatus();
    } else if (cmd.rfind("set ", 0) == 0) {
        std::string rest = trim(cmd.substr(4));
        size_t sp = rest.find(' ');
        if (sp == std::string::npos) {
            printf("[CLI] Format: set <key> <value>\n");
        } else {
            applySetting(rest.substr(0, sp), rest.substr(sp + 1));
        }
    } else if (cmd == "test start") {
        startTestSequence();
    } else if (cmd == "test stop") {
        stopTestSequence();
    } else if (cmd == "test status") {
        xSemaphoreTake(mutex_, portMAX_DELAY);
        TestStatus ts = math_.testStatus();
        xSemaphoreGive(mutex_);
        printf("[TEST] state=%s cycle=%u/%u passed=%u failed=%u T=[%.2f..%.2f] C I_max=%.3f A\n",
               MathProcessor::testStateToStr(ts.state), ts.currentCycle, ts.targetCycles,
               ts.passedCycles, ts.failedCycles, ts.minTempSeenC, ts.maxTempSeenC, ts.maxCurrentSeenA);
    } else if (cmd == "sign") {
        triggerSignAction("CLI/BLE");
    } else if (cmd == "login") {
        NetCommand c{};
        c.type = NetCmdType::LOGIN;
        enqueueNetCmd(c);
    } else if (cmd == "limits") {
        NetCommand c{};
        c.type = NetCmdType::FETCH_LIMITS;
        enqueueNetCmd(c);
    } else if (cmd.rfind("qr ", 0) == 0) {
        NetCommand c{};
        c.type = NetCmdType::QR_LOOKUP;
        std::string code = trim(cmd.substr(3));
        std::strncpy(c.text, code.c_str(), sizeof(c.text) - 1);
        enqueueNetCmd(c);
    } else if (cmd == "send") {
        QueuedMeasurement item{};
        bool ready = false;
        xSemaphoreTake(mutex_, portMAX_DELAY);
        if (hasSample_) {
            item.protocolId = cfg_.protocolId;
            item.deviceId = cfg_.deviceId;
            item.temperatureC = lastSample_.emaTempC;
            item.currentA = lastSample_.emaCurrentA;
            item.measuredAtUtc = api_.getUtcIsoTimestamp();
            ready = true;
        }
        xSemaphoreGive(mutex_);
        if (ready) {
            NetCommand c{};
            c.type = NetCmdType::SEND_MEAS;
            c.meas = item;
            enqueueNetCmd(c);
        } else {
            printf("[CLI] No sample yet\n");
        }
    } else if (cmd == "flush") {
        NetCommand c{};
        c.type = NetCmdType::FLUSH_QUEUE;
        enqueueNetCmd(c);
    } else if (cmd == "qclear") {
        queue_.clear();
        ESP_LOGI(TAG, "Offline queue cleared");
    } else if (cmd == "reset_energy") {
        xSemaphoreTake(mutex_, portMAX_DELAY);
        math_.resetAll();
        xSemaphoreGive(mutex_);
        ESP_LOGI(TAG, "Math filters and energy reset");
    } else if (cmd == "factory") {
        xSemaphoreTake(mutex_, portMAX_DELAY);
        store_.factoryReset(cfg_, limits_);
        api_.clearToken();
        math_.resetAll();
        lastUploadedMeasId_ = -1;
        lastUploadedSigned_ = false;
        xSemaphoreGive(mutex_);
        NetCommand c{};
        c.type = NetCmdType::RECONNECT_WIFI;
        enqueueNetCmd(c);
        ESP_LOGI(TAG, "Factory reset complete");
    } else if (cmd == "reboot") {
        ESP_LOGI(TAG, "Rebooting...");
        vTaskDelay(pdMS_TO_TICKS(150));
        esp_restart();
    } else {
        printf("[CLI] Unknown command: '%s' (type help)\n", cmd.c_str());
    }
}

void AppController::sensorTaskEntry(void* arg) {
    static_cast<AppController*>(arg)->sensorTaskLoop();
}

void AppController::networkTaskEntry(void* arg) {
    static_cast<AppController*>(arg)->networkTaskLoop();
}

void AppController::sensorTaskLoop() {
    uint32_t lastSampleMs = 0;
    uint32_t lastUploadMs = 0;
    uint32_t lastBlinkMs = 0;
    bool blinkState = false;

    while (true) {
        uint32_t t = nowMs();

        if (sensors_.pollSignButton(t)) {
            triggerSignAction("GPIO32 Button");
        }

        DeviceConfig cfgCopy;
        xSemaphoreTake(mutex_, portMAX_DELAY);
        cfgCopy = cfg_;
        xSemaphoreGive(mutex_);

        if (t - lastSampleMs >= cfgCopy.sampleIntervalMs) {
            lastSampleMs = t;
            float rawT = 0.0f;
            float rawI = 0.0f;
            sensors_.readRaw(cfgCopy.useSimulatedSensors, t, rawT, rawI);

            ProcessedSample sample;
            bool sendCycle = false;
            TestStatus tsBefore;
            TestStatus tsAfter;
            QueuedMeasurement cycleMeas{};

            xSemaphoreTake(mutex_, portMAX_DELAY);
            tsBefore = math_.testStatus();
            sample = math_.update(rawT, rawI, t, cfg_, limits_);
            lastSample_ = sample;
            hasSample_ = true;
            sendCycle = math_.stepTest(sample, cfg_, t);
            tsAfter = math_.testStatus();
            if (sendCycle) {
                cycleMeas.protocolId = cfg_.protocolId;
                cycleMeas.deviceId = cfg_.deviceId;
                cycleMeas.temperatureC = sample.emaTempC;
                cycleMeas.currentA = sample.emaCurrentA;
                cycleMeas.measuredAtUtc = api_.getUtcIsoTimestamp();
            }
            xSemaphoreGive(mutex_);

            ESP_LOGI("SMP",
                     "T=%.2f (raw %.2f, sd %.2f) C | I=%.3f (sd %.3f) A | P=%.2f W E=%.1f J | dT/dt=%.2f C/m Tp=%.2f C | %s",
                     sample.emaTempC, sample.rawTempC, sample.tempStdC,
                     sample.emaCurrentA, sample.currentStdA,
                     sample.powerW, sample.energyJ,
                     sample.tempSlopeCPerMin, sample.predictedTempC,
                     MathProcessor::alertLevelToStr(sample.alertLevel));

            if (bleServiceIsConnected()) {
                bleServiceNotifyTelemetry(buildTelemetryJson());
            }

            if (sendCycle) {
                ESP_LOGI("TEST", "Cycle %u/%u finished (%s)",
                         tsAfter.currentCycle, tsAfter.targetCycles,
                         sample.withinLimits ? "PASS" : "FAIL");
                NetCommand c{};
                c.type = NetCmdType::SEND_MEAS;
                c.meas = cycleMeas;
                enqueueNetCmd(c);
                if (tsBefore.state == TestState::RUNNING && tsAfter.state != TestState::RUNNING) {
                    ESP_LOGI("TEST", "=== TEST COMPLETE: %s (pass=%u, fail=%u) ===",
                             MathProcessor::testStateToStr(tsAfter.state),
                             tsAfter.passedCycles, tsAfter.failedCycles);
                }
            }
        }

        if (hasSample_ && (t - lastUploadMs >= cfgCopy.uploadIntervalMs)) {
            lastUploadMs = t;
            QueuedMeasurement item{};
            xSemaphoreTake(mutex_, portMAX_DELAY);
            item.protocolId = cfg_.protocolId;
            item.deviceId = cfg_.deviceId;
            item.temperatureC = lastSample_.emaTempC;
            item.currentA = lastSample_.emaCurrentA;
            item.measuredAtUtc = api_.getUtcIsoTimestamp();
            xSemaphoreGive(mutex_);

            NetCommand c{};
            c.type = NetCmdType::SEND_MEAS;
            c.meas = item;
            enqueueNetCmd(c);
        }

        if (t - lastBlinkMs >= 350) {
            lastBlinkMs = t;
            blinkState = !blinkState;
        }
        xSemaphoreTake(mutex_, portMAX_DELAY);
        AlertLevel lvl = hasSample_ ? lastSample_.alertLevel : AlertLevel::NORMAL;
        bool blueOn = (t < blueLedUntilMs_);
        xSemaphoreGive(mutex_);
        sensors_.setLeds(lvl, blinkState, blueOn);

        vTaskDelay(pdMS_TO_TICKS(25));
    }
}

void AppController::drainOfflineQueue(uint8_t maxItems) {
    if (!wifiConnected_) return;

    DeviceConfig cfgCopy;
    xSemaphoreTake(mutex_, portMAX_DELAY);
    cfgCopy = cfg_;
    xSemaphoreGive(mutex_);
    if (cfgCopy.authPassword.empty()) return;

    for (uint8_t i = 0; i < maxItems; ++i) {
        QueuedMeasurement item;
        if (!queue_.peek(item)) return;

        int measId = -1;
        bool within = true;
        SendStatus st = api_.sendMeasurement(cfgCopy, item, measId, within);
        if (st == SendStatus::OK) {
            bool signedOk = true;
            if (item.signAfterUpload && measId > 0) {
                SendStatus sst = api_.signMeasurement(cfgCopy, item.protocolId, measId);
                signedOk = (sst == SendStatus::OK || sst == SendStatus::PERMANENT_ERROR);
                if (sst == SendStatus::RETRYABLE_ERROR) {
                    xSemaphoreTake(mutex_, portMAX_DELAY);
                    pendingSignProtoId_ = item.protocolId;
                    pendingSignMeasId_ = measId;
                    xSemaphoreGive(mutex_);
                }
            }
            queue_.popFront();
            ESP_LOGI("QUEUE", "Flushed item -> id=%d in_limits=%d signed=%d (left=%u)",
                     measId, within ? 1 : 0, (item.signAfterUpload && signedOk) ? 1 : 0,
                     static_cast<unsigned>(queue_.count()));
        } else if (st == SendStatus::PERMANENT_ERROR) {
            queue_.popFront();
            ESP_LOGW("QUEUE", "Dropped item due to permanent HTTP error");
        } else {
            break;
        }
    }
}

void AppController::processNetCommand(const NetCommand& cmd) {
    DeviceConfig cfgCopy;
    xSemaphoreTake(mutex_, portMAX_DELAY);
    cfgCopy = cfg_;
    xSemaphoreGive(mutex_);

    switch (cmd.type) {
        case NetCmdType::RECONNECT_WIFI:
            applyWifiConfigAndConnect();
            break;
        case NetCmdType::LOGIN:
            if (wifiConnected_) {
                api_.ensureSntpStarted();
                api_.login(cfgCopy);
            }
            break;
        case NetCmdType::FETCH_LIMITS:
            if (wifiConnected_) {
                ProtocolLimits fetched;
                if (api_.fetchProtocolLimits(cfgCopy, fetched)) {
                    xSemaphoreTake(mutex_, portMAX_DELAY);
                    limits_ = fetched;
                    store_.saveLimits(limits_);
                    xSemaphoreGive(mutex_);
                }
            }
            break;
        case NetCmdType::QR_LOOKUP:
            if (wifiConnected_) {
                api_.lookupProductByQr(cfgCopy, cmd.text);
            } else {
                ESP_LOGW(TAG, "Offline: cannot look up QR");
            }
            break;
        case NetCmdType::SEND_MEAS: {
            if (wifiConnected_ && !cfgCopy.authPassword.empty()) {
                int measId = -1;
                bool within = true;
                SendStatus st = api_.sendMeasurement(cfgCopy, cmd.meas, measId, within);
                if (st == SendStatus::OK) {
                    bool isSigned = false;
                    if (cmd.meas.signAfterUpload && measId > 0) {
                        SendStatus sst = api_.signMeasurement(cfgCopy, cmd.meas.protocolId, measId);
                        if (sst == SendStatus::OK) {
                            isSigned = true;
                        } else if (sst == SendStatus::RETRYABLE_ERROR) {
                            xSemaphoreTake(mutex_, portMAX_DELAY);
                            pendingSignProtoId_ = cmd.meas.protocolId;
                            pendingSignMeasId_ = measId;
                            xSemaphoreGive(mutex_);
                        }
                    }
                    xSemaphoreTake(mutex_, portMAX_DELAY);
                    lastUploadedMeasId_ = measId;
                    lastUploadedProtoId_ = cmd.meas.protocolId;
                    lastUploadedSigned_ = isSigned;
                    xSemaphoreGive(mutex_);
                    ESP_LOGI("API", "Uploaded id=%d T=%.2f C I=%.3f A in_limits=%d signed=%d",
                             measId, cmd.meas.temperatureC, cmd.meas.currentA,
                             within ? 1 : 0, isSigned ? 1 : 0);
                    drainOfflineQueue(2);
                    break;
                }
                if (st == SendStatus::PERMANENT_ERROR) {
                    break;
                }
            }
            if (queue_.enqueue(cmd.meas, cfgCopy.maxQueueItems)) {
                ESP_LOGI("QUEUE", "Saved offline (%u / %u)",
                         static_cast<unsigned>(queue_.count()), cfgCopy.maxQueueItems);
            }
            break;
        }
        case NetCmdType::SIGN_MEAS: {
            if (!wifiConnected_) {
                ESP_LOGW(TAG, "Offline: pending sign kept for retry (#%d)", cmd.measurementId);
                break;
            }
            SendStatus st = api_.signMeasurement(cfgCopy, cmd.protocolId, cmd.measurementId);
            if (st == SendStatus::OK || st == SendStatus::PERMANENT_ERROR) {
                xSemaphoreTake(mutex_, portMAX_DELAY);
                if (lastUploadedMeasId_ == cmd.measurementId && lastUploadedProtoId_ == cmd.protocolId) {
                    lastUploadedSigned_ = true;
                }
                if (pendingSignMeasId_ == cmd.measurementId && pendingSignProtoId_ == cmd.protocolId) {
                    pendingSignMeasId_ = -1;
                    pendingSignProtoId_ = -1;
                }
                xSemaphoreGive(mutex_);
            }
            break;
        }
        case NetCmdType::FLUSH_QUEUE:
            drainOfflineQueue(10);
            break;
    }
}

void AppController::networkTaskLoop() {
    uint32_t lastWifiTryMs = 0;
    uint32_t lastSignRetryMs = 0;

    while (true) {
        uint32_t t = nowMs();
        if (!wifiConnected_ && wifiNeedConnect_ && (lastWifiTryMs == 0 || t - lastWifiTryMs >= 10000)) {
            lastWifiTryMs = t;
            applyWifiConfigAndConnect();
        }

        NetCommand* cmd = nullptr;
        if (xQueueReceive(netQueue_, &cmd, pdMS_TO_TICKS(250)) == pdTRUE && cmd) {
            std::unique_ptr<NetCommand> guard(cmd);
            processNetCommand(*cmd);
        }


        if (wifiConnected_ && t - lastSignRetryMs >= 5000) {
            lastSignRetryMs = t;
            int pId = -1;
            int mId = -1;
            xSemaphoreTake(mutex_, portMAX_DELAY);
            pId = pendingSignProtoId_;
            mId = pendingSignMeasId_;
            xSemaphoreGive(mutex_);
            if (mId > 0 && pId > 0) {
                NetCommand sc{};
                sc.type = NetCmdType::SIGN_MEAS;
                sc.protocolId = pId;
                sc.measurementId = mId;
                processNetCommand(sc);
            }
        }
    }
}
