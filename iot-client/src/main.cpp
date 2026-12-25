#include "app_controller.hpp"
#include "esp_log.h"

static AppController g_controller;

extern "C" void app_main(void) {
    ESP_LOGI("MAIN", "ProofBase IoT Client (ESP-IDF + FreeRTOS) starting...");
    g_controller.init();
    g_controller.startTasks();
}
