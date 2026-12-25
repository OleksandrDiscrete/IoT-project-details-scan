#include "config_store.hpp"

#include <cstring>

#include "esp_err.h"
#include "esp_log.h"
#include "nvs.h"
#include "nvs_flash.h"

static const char* TAG = "CFG";
static constexpr const char* NS_CFG = "pbcfg";
static constexpr const char* NS_LIM = "pblimits";

namespace {

std::string nvsGetStr(nvs_handle_t h, const char* key, const std::string& defVal) {
    size_t required = 0;
    esp_err_t err = nvs_get_str(h, key, nullptr, &required);
    if (err != ESP_OK || required == 0) {
        return defVal;
    }
    std::string out(required - 1, '\0');
    err = nvs_get_str(h, key, out.data(), &required);
    return (err == ESP_OK) ? out : defVal;
}

float nvsGetFloat(nvs_handle_t h, const char* key, float defVal) {
    uint32_t raw = 0;
    if (nvs_get_u32(h, key, &raw) != ESP_OK) {
        return defVal;
    }
    float out = defVal;
    std::memcpy(&out, &raw, sizeof(out));
    return out;
}

void nvsSetFloat(nvs_handle_t h, const char* key, float val) {
    uint32_t raw = 0;
    std::memcpy(&raw, &val, sizeof(raw));
    nvs_set_u32(h, key, raw);
}

bool nvsGetBool(nvs_handle_t h, const char* key, bool defVal) {
    uint8_t v = defVal ? 1 : 0;
    if (nvs_get_u8(h, key, &v) != ESP_OK) {
        return defVal;
    }
    return v != 0;
}

void nvsSetBool(nvs_handle_t h, const char* key, bool val) {
    nvs_set_u8(h, key, val ? 1 : 0);
}

}  // namespace

void ConfigStore::initNvs() {
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_LOGW(TAG, "Reinitializing NVS partition");
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
}

void ConfigStore::setDefaults(DeviceConfig& cfg) {
    cfg = DeviceConfig{};
    cfg.wifiSsid = "Wokwi-GUEST";
    cfg.wifiPassword = "";
    cfg.apiBaseUrl = "http://host.wokwi.internal:8000";
    cfg.tlsInsecure = true;
    cfg.authEmail = "engineer@proofbase.ua";
    cfg.authPassword = "";
    cfg.deviceId = "ESP32-BENCH-01";
    cfg.protocolId = 2;
    cfg.sampleIntervalMs = 2000;
    cfg.uploadIntervalMs = 10000;
    cfg.nominalVoltageV = 12.0f;
    cfg.tempOffsetC = 0.0f;
    cfg.currentOffsetA = 0.0f;
    cfg.currentScale = 1.0f;
    cfg.emaAlpha = 0.35f;
    cfg.hysteresisTempC = 1.0f;
    cfg.hysteresisCurrentA = 0.05f;
    cfg.predictHorizonSec = 60.0f;
    cfg.useSimulatedSensors = false;
    cfg.bleEnabled = false;
    cfg.maxQueueItems = 100;
    cfg.testCycles = 5;
    cfg.testIntervalMs = 4000;
    cfg.useLocalLimits = false;
    cfg.localMinTempC = 15.0f;
    cfg.localMaxTempC = 65.0f;
    cfg.localMinCurrentA = 0.1f;
    cfg.localMaxCurrentA = 2.0f;
}

void ConfigStore::load(DeviceConfig& cfg) {
    setDefaults(cfg);
    nvs_handle_t h;
    if (nvs_open(NS_CFG, NVS_READONLY, &h) != ESP_OK) {
        return;
    }
    cfg.wifiSsid = nvsGetStr(h, "wifi_ssid", cfg.wifiSsid);
    cfg.wifiPassword = nvsGetStr(h, "wifi_pass", cfg.wifiPassword);
    cfg.apiBaseUrl = nvsGetStr(h, "api_url", cfg.apiBaseUrl);
    cfg.tlsInsecure = nvsGetBool(h, "tls_insec", cfg.tlsInsecure);
    cfg.authEmail = nvsGetStr(h, "email", cfg.authEmail);
    cfg.authPassword = nvsGetStr(h, "pass", cfg.authPassword);
    cfg.deviceId = nvsGetStr(h, "dev_id", cfg.deviceId);
    int32_t protoId = cfg.protocolId;
    if (nvs_get_i32(h, "proto_id", &protoId) == ESP_OK) {
        cfg.protocolId = static_cast<int>(protoId);
    }
    nvs_get_u32(h, "smp_ms", &cfg.sampleIntervalMs);
    nvs_get_u32(h, "upl_ms", &cfg.uploadIntervalMs);
    cfg.nominalVoltageV = nvsGetFloat(h, "v_nom", cfg.nominalVoltageV);
    cfg.tempOffsetC = nvsGetFloat(h, "t_off", cfg.tempOffsetC);
    cfg.currentOffsetA = nvsGetFloat(h, "i_off", cfg.currentOffsetA);
    cfg.currentScale = nvsGetFloat(h, "i_scale", cfg.currentScale);
    cfg.emaAlpha = nvsGetFloat(h, "ema_a", cfg.emaAlpha);
    cfg.hysteresisTempC = nvsGetFloat(h, "hyst_t", cfg.hysteresisTempC);
    cfg.hysteresisCurrentA = nvsGetFloat(h, "hyst_i", cfg.hysteresisCurrentA);
    cfg.predictHorizonSec = nvsGetFloat(h, "pred_s", cfg.predictHorizonSec);
    cfg.useSimulatedSensors = nvsGetBool(h, "sim_mode", cfg.useSimulatedSensors);
    cfg.bleEnabled = nvsGetBool(h, "ble_en", cfg.bleEnabled);
    nvs_get_u16(h, "q_max", &cfg.maxQueueItems);
    nvs_get_u16(h, "t_cycles", &cfg.testCycles);
    nvs_get_u32(h, "t_int_ms", &cfg.testIntervalMs);
    cfg.useLocalLimits = nvsGetBool(h, "use_llim", cfg.useLocalLimits);
    cfg.localMinTempC = nvsGetFloat(h, "loc_mint", cfg.localMinTempC);
    cfg.localMaxTempC = nvsGetFloat(h, "loc_maxt", cfg.localMaxTempC);
    cfg.localMinCurrentA = nvsGetFloat(h, "loc_mini", cfg.localMinCurrentA);
    cfg.localMaxCurrentA = nvsGetFloat(h, "loc_maxi", cfg.localMaxCurrentA);
    nvs_close(h);
}

void ConfigStore::save(const DeviceConfig& cfg) {
    nvs_handle_t h;
    if (nvs_open(NS_CFG, NVS_READWRITE, &h) != ESP_OK) {
        ESP_LOGE(TAG, "Failed to open NVS namespace %s", NS_CFG);
        return;
    }
    nvs_set_str(h, "wifi_ssid", cfg.wifiSsid.c_str());
    nvs_set_str(h, "wifi_pass", cfg.wifiPassword.c_str());
    nvs_set_str(h, "api_url", cfg.apiBaseUrl.c_str());
    nvsSetBool(h, "tls_insec", cfg.tlsInsecure);
    nvs_set_str(h, "email", cfg.authEmail.c_str());
    nvs_set_str(h, "pass", cfg.authPassword.c_str());
    nvs_set_str(h, "dev_id", cfg.deviceId.c_str());
    nvs_set_i32(h, "proto_id", static_cast<int32_t>(cfg.protocolId));
    nvs_set_u32(h, "smp_ms", cfg.sampleIntervalMs);
    nvs_set_u32(h, "upl_ms", cfg.uploadIntervalMs);
    nvsSetFloat(h, "v_nom", cfg.nominalVoltageV);
    nvsSetFloat(h, "t_off", cfg.tempOffsetC);
    nvsSetFloat(h, "i_off", cfg.currentOffsetA);
    nvsSetFloat(h, "i_scale", cfg.currentScale);
    nvsSetFloat(h, "ema_a", cfg.emaAlpha);
    nvsSetFloat(h, "hyst_t", cfg.hysteresisTempC);
    nvsSetFloat(h, "hyst_i", cfg.hysteresisCurrentA);
    nvsSetFloat(h, "pred_s", cfg.predictHorizonSec);
    nvsSetBool(h, "sim_mode", cfg.useSimulatedSensors);
    nvsSetBool(h, "ble_en", cfg.bleEnabled);
    nvs_set_u16(h, "q_max", cfg.maxQueueItems);
    nvs_set_u16(h, "t_cycles", cfg.testCycles);
    nvs_set_u32(h, "t_int_ms", cfg.testIntervalMs);
    nvsSetBool(h, "use_llim", cfg.useLocalLimits);
    nvsSetFloat(h, "loc_mint", cfg.localMinTempC);
    nvsSetFloat(h, "loc_maxt", cfg.localMaxTempC);
    nvsSetFloat(h, "loc_mini", cfg.localMinCurrentA);
    nvsSetFloat(h, "loc_maxi", cfg.localMaxCurrentA);
    nvs_commit(h);
    nvs_close(h);
}

void ConfigStore::loadLimits(ProtocolLimits& limits) {
    limits = ProtocolLimits{};
    nvs_handle_t h;
    if (nvs_open(NS_LIM, NVS_READONLY, &h) != ESP_OK) {
        return;
    }
    limits.loaded = nvsGetBool(h, "loaded", false);
    limits.status = nvsGetStr(h, "status", "unknown");
    limits.hasMinTemp = nvsGetBool(h, "h_mint", false);
    limits.minTempC = nvsGetFloat(h, "mint", 0.0f);
    limits.hasMaxTemp = nvsGetBool(h, "h_maxt", false);
    limits.maxTempC = nvsGetFloat(h, "maxt", 0.0f);
    limits.hasMinCurrent = nvsGetBool(h, "h_mini", false);
    limits.minCurrentA = nvsGetFloat(h, "mini", 0.0f);
    limits.hasMaxCurrent = nvsGetBool(h, "h_maxi", false);
    limits.maxCurrentA = nvsGetFloat(h, "maxi", 0.0f);
    nvs_close(h);
}

void ConfigStore::saveLimits(const ProtocolLimits& limits) {
    nvs_handle_t h;
    if (nvs_open(NS_LIM, NVS_READWRITE, &h) != ESP_OK) {
        return;
    }
    nvsSetBool(h, "loaded", limits.loaded);
    nvs_set_str(h, "status", limits.status.c_str());
    nvsSetBool(h, "h_mint", limits.hasMinTemp);
    nvsSetFloat(h, "mint", limits.minTempC);
    nvsSetBool(h, "h_maxt", limits.hasMaxTemp);
    nvsSetFloat(h, "maxt", limits.maxTempC);
    nvsSetBool(h, "h_mini", limits.hasMinCurrent);
    nvsSetFloat(h, "mini", limits.minCurrentA);
    nvsSetBool(h, "h_maxi", limits.hasMaxCurrent);
    nvsSetFloat(h, "maxi", limits.maxCurrentA);
    nvs_commit(h);
    nvs_close(h);
}

void ConfigStore::factoryReset(DeviceConfig& cfg, ProtocolLimits& limits) {
    nvs_handle_t h;
    if (nvs_open(NS_CFG, NVS_READWRITE, &h) == ESP_OK) {
        nvs_erase_all(h);
        nvs_commit(h);
        nvs_close(h);
    }
    if (nvs_open(NS_LIM, NVS_READWRITE, &h) == ESP_OK) {
        nvs_erase_all(h);
        nvs_commit(h);
        nvs_close(h);
    }
    setDefaults(cfg);
    limits = ProtocolLimits{};
}
