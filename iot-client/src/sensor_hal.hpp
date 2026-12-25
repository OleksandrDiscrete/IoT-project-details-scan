#pragma once

#include <cstdint>

#include "esp_adc/adc_oneshot.h"
#include "math_processor.hpp"

class SensorHal {
public:
    static constexpr int PIN_TEMP_ADC_GPIO = 34;
    static constexpr int PIN_CURRENT_ADC_GPIO = 35;
    static constexpr int PIN_BTN_SIGN_GPIO = 32;
    static constexpr int PIN_LED_GREEN_GPIO = 26;
    static constexpr int PIN_LED_RED_GPIO = 27;
    static constexpr int PIN_LED_BLUE_GPIO = 25;

    void init();
    void readRaw(bool simulated, uint32_t nowMs, float& tempC, float& currentA);
    bool pollSignButton(uint32_t nowMs);
    void setLeds(AlertLevel level, bool blinkOn, bool blueOn);

private:
    adc_oneshot_unit_handle_t adcUnit_ = nullptr;
    int lastBtnRaw_ = 1;
    bool btnStablePressed_ = false;
    uint32_t btnChangeMs_ = 0;

    int readAdcAveraged(adc_channel_t channel, uint8_t samples = 4);
};
