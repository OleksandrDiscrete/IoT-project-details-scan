#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

struct QueuedMeasurement {
    int protocolId = 0;
    std::string deviceId;
    float temperatureC = 0.0f;
    float currentA = 0.0f;
    std::string measuredAtUtc;
    bool signAfterUpload = false;
};

class OfflineQueue {
public:
    bool init();
    size_t count();
    bool enqueue(const QueuedMeasurement& item, uint16_t maxItems);
    bool peek(QueuedMeasurement& out);
    bool popFront();
    void clear();

private:
    static constexpr const char* QUEUE_PATH = "/spiffs/queue.jsonl";
    static constexpr const char* TMP_PATH = "/spiffs/queue.tmp";
    static bool parseLine(const char* line, QueuedMeasurement& out);
};
