#include "cli_handler.hpp"

#include <string>

#include "app_controller.hpp"
#include "driver/uart.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static void cliTaskEntry(void* arg) {
    auto* app = static_cast<AppController*>(arg);
    uart_driver_install(UART_NUM_0, 1024, 0, 0, nullptr, 0);

    app->executeCommand("help");

    std::string line;
    uint8_t buf[64];
    while (true) {
        int len = uart_read_bytes(UART_NUM_0, buf, sizeof(buf), pdMS_TO_TICKS(50));
        if (len <= 0) continue;

        for (int i = 0; i < len; ++i) {
            char c = static_cast<char>(buf[i]);
            if (c == '\r') continue;
            if (c == '\n') {
                if (!line.empty()) {
                    app->executeCommand(line);
                    line.clear();
                }
            } else if (line.size() < 256) {
                line.push_back(c);
            }
        }
    }
}

void cliTaskStart(AppController* app) {
    xTaskCreate(cliTaskEntry, "cli_task", 6144, app, 3, nullptr);
}
