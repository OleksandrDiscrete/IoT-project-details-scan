#include "offline_queue.hpp"

#include <cmath>
#include <cstdio>
#include <cstring>

#include "cJSON.h"
#include "esp_log.h"
#include "esp_spiffs.h"

static const char* TAG = "QUEUE";

bool OfflineQueue::init() {
    esp_vfs_spiffs_conf_t conf = {};
    conf.base_path = "/spiffs";
    conf.partition_label = "storage";
    conf.max_files = 4;
    conf.format_if_mount_failed = true;

    esp_err_t err = esp_vfs_spiffs_register(&conf);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "SPIFFS mount failed: %s", esp_err_to_name(err));
        return false;
    }
    return true;
}

bool OfflineQueue::parseLine(const char* line, QueuedMeasurement& out) {
    cJSON* root = cJSON_Parse(line);
    if (!root) {
        return false;
    }
    cJSON* proto = cJSON_GetObjectItem(root, "protocol_id");
    cJSON* dev = cJSON_GetObjectItem(root, "device_id");
    cJSON* temp = cJSON_GetObjectItem(root, "temperature_c");
    cJSON* curr = cJSON_GetObjectItem(root, "current_a");
    cJSON* ts = cJSON_GetObjectItem(root, "measured_at");
    cJSON* sign = cJSON_GetObjectItem(root, "sign");

    bool ok = cJSON_IsNumber(proto) && cJSON_IsString(dev) &&
              cJSON_IsNumber(temp) && cJSON_IsNumber(curr);
    if (ok) {
        out.protocolId = proto->valueint;
        out.deviceId = dev->valuestring;
        out.temperatureC = static_cast<float>(temp->valuedouble);
        out.currentA = static_cast<float>(curr->valuedouble);
        out.measuredAtUtc = cJSON_IsString(ts) ? ts->valuestring : "";
        out.signAfterUpload = cJSON_IsBool(sign) ? cJSON_IsTrue(sign) : false;
        ok = out.protocolId > 0 && !out.deviceId.empty();
    }
    cJSON_Delete(root);
    return ok;
}

size_t OfflineQueue::count() {
    FILE* f = std::fopen(QUEUE_PATH, "r");
    if (!f) {
        return 0;
    }
    char buf[384];
    size_t cnt = 0;
    while (std::fgets(buf, sizeof(buf), f)) {
        if (buf[0] != '\n' && buf[0] != '\r' && buf[0] != '\0') {
            ++cnt;
        }
    }
    std::fclose(f);
    return cnt;
}

bool OfflineQueue::enqueue(const QueuedMeasurement& item, uint16_t maxItems) {
    if (maxItems == 0) maxItems = 1;
    size_t cur = count();
    while (cur >= maxItems) {
        if (!popFront()) break;
        --cur;
    }

    cJSON* root = cJSON_CreateObject();
    if (!root) return false;
    cJSON_AddNumberToObject(root, "protocol_id", item.protocolId);
    cJSON_AddStringToObject(root, "device_id", item.deviceId.c_str());
    float t = std::isfinite(item.temperatureC) ? std::round(item.temperatureC * 100.0f) / 100.0f : 0.0f;
    float i = std::isfinite(item.currentA) ? std::round(item.currentA * 1000.0f) / 1000.0f : 0.0f;
    cJSON_AddNumberToObject(root, "temperature_c", t);
    cJSON_AddNumberToObject(root, "current_a", i);
    if (!item.measuredAtUtc.empty()) {
        cJSON_AddStringToObject(root, "measured_at", item.measuredAtUtc.c_str());
    }
    cJSON_AddBoolToObject(root, "sign", item.signAfterUpload);

    char* line = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    if (!line) return false;

    FILE* f = std::fopen(QUEUE_PATH, "a");
    if (!f) {
        cJSON_free(line);
        ESP_LOGE(TAG, "Cannot open %s for append", QUEUE_PATH);
        return false;
    }
    std::fprintf(f, "%s\n", line);
    std::fclose(f);
    cJSON_free(line);
    return true;
}

bool OfflineQueue::peek(QueuedMeasurement& out) {
    FILE* f = std::fopen(QUEUE_PATH, "r");
    if (!f) return false;
    char buf[384];
    while (std::fgets(buf, sizeof(buf), f)) {
        if (buf[0] != '\n' && buf[0] != '\r' && buf[0] != '\0') {
            if (parseLine(buf, out)) {
                std::fclose(f);
                return true;
            }
        }
    }
    std::fclose(f);
    return false;
}

bool OfflineQueue::popFront() {
    FILE* src = std::fopen(QUEUE_PATH, "r");
    if (!src) return false;
    FILE* dst = std::fopen(TMP_PATH, "w");
    if (!dst) {
        std::fclose(src);
        return false;
    }
    char buf[384];
    bool skipped = false;
    size_t remaining = 0;
    while (std::fgets(buf, sizeof(buf), src)) {
        if (buf[0] == '\n' || buf[0] == '\r' || buf[0] == '\0') continue;
        if (!skipped) {
            skipped = true;
            continue;
        }
        std::fputs(buf, dst);
        ++remaining;
    }
    std::fclose(src);
    std::fclose(dst);

    std::remove(QUEUE_PATH);
    if (remaining > 0) {
        std::rename(TMP_PATH, QUEUE_PATH);
    } else {
        std::remove(TMP_PATH);
    }
    return skipped;
}

void OfflineQueue::clear() {
    std::remove(QUEUE_PATH);
    std::remove(TMP_PATH);
}
