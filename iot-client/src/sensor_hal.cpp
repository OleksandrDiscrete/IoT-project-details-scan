#include "sensor_hal.hpp"

#include <cmath>
#include <cstdlib>

#include "driver/gpio.h"
#include "esp_err.h"

#ifdef ADC_ATTEN_DB_12
static constexpr adc_atten_t kAdcAtten = ADC_ATTEN_DB_12;
#else
static constexpr adc_atten_t kAdcAtten = ADC_ATTEN_DB_11;
#endif

void SensorHal::init() {
    adc_oneshot_unit_init_cfg_t unitCfg = {};
    unitCfg.unit_id = ADC_UNIT_1;
    ESP_ERROR_CHECK(adc_oneshot_new_unit(&unitCfg, &adcUnit_));

    adc_oneshot_chan_cfg_t chanCfg = {};
    chanCfg.bitwidth = ADC_BITWIDTH_DEFAULT;
    chanCfg.atten = kAdcAtten;
    ESP_ERROR_CHECK(adc_oneshot_config_channel(adcUnit_, ADC_CHANNEL_6, &chanCfg));
    ESP_ERROR_CHECK(adc_oneshot_config_channel(adcUnit_, ADC_CHANNEL_7, &chanCfg));

    gpio_config_t btnCfg = {};
    btnCfg.pin_bit_mask = (1ULL << PIN_BTN_SIGN_GPIO);
    btnCfg.mode = GPIO_MODE_INPUT;
    btnCfg.pull_up_en = GPIO_PULLUP_ENABLE;
    btnCfg.pull_down_en = GPIO_PULLDOWN_DISABLE;
    btnCfg.intr_type = GPIO_INTR_DISABLE;
    ESP_ERROR_CHECK(gpio_config(&btnCfg));

    gpio_config_t ledCfg = {};
    ledCfg.pin_bit_mask = (1ULL << PIN_LED_GREEN_GPIO) |
                          (1ULL << PIN_LED_RED_GPIO) |
                          (1ULL << PIN_LED_BLUE_GPIO);
    ledCfg.mode = GPIO_MODE_OUTPUT;
    ledCfg.pull_up_en = GPIO_PULLUP_DISABLE;
    ledCfg.pull_down_en = GPIO_PULLDOWN_DISABLE;
    ledCfg.intr_type = GPIO_INTR_DISABLE;
    ESP_ERROR_CHECK(gpio_config(&ledCfg));

    gpio_set_level(static_cast<gpio_num_t>(PIN_LED_GREEN_GPIO), 0);
    gpio_set_level(static_cast<gpio_num_t>(PIN_LED_RED_GPIO), 0);
    gpio_set_level(static_cast<gpio_num_t>(PIN_LED_BLUE_GPIO), 0);
}

int SensorHal::readAdcAveraged(adc_channel_t channel, uint8_t samples) {
    int sum = 0;
    for (uint8_t i = 0; i < samples; ++i) {
        int val = 0;
        if (adc_oneshot_read(adcUnit_, channel, &val) == ESP_OK) {
            sum += val;
        }
    }
    return sum / static_cast<int>(samples);
}

void SensorHal::readRaw(bool simulated, uint32_t nowMs, float& tempC, float& currentA) {
    if (!simulated) {
        int adcT = readAdcAveraged(ADC_CHANNEL_6);
        int adcI = readAdcAveraged(ADC_CHANNEL_7);
        tempC = (static_cast<float>(adcT) / 4095.0f) * 100.0f;
        currentA = (static_cast<float>(adcI) / 4095.0f) * 3.0f;
        return;
    }

    float phase = std::fmod(static_cast<float>(nowMs) / 1000.0f, 60.0f);
    float noise = static_cast<float>((std::rand() % 31) - 15) / 100.0f;
    if (phase < 20.0f) {
        tempC = 32.0f + phase * 0.4f + noise;
        currentA = 1.0f + 0.05f * std::sin(phase) + noise * 0.1f;
    } else if (phase < 40.0f) {
        tempC = 40.0f + (phase - 20.0f) * 1.6f + noise;
        currentA = 1.4f + (phase - 20.0f) * 0.04f;
    } else {
        tempC = 72.0f - (phase - 40.0f) * 2.0f + noise;
        currentA = 1.1f + noise * 0.05f;
    }
    if (currentA < 0.0f) currentA = 0.0f;
}

bool SensorHal::pollSignButton(uint32_t nowMs) {
    int raw = gpio_get_level(static_cast<gpio_num_t>(PIN_BTN_SIGN_GPIO));
    if (raw != lastBtnRaw_) {
        lastBtnRaw_ = raw;
        btnChangeMs_ = nowMs;
    }
    if (nowMs - btnChangeMs_ < 50) {
        return false;
    }
    bool pressed = (raw == 0);
    if (pressed && !btnStablePressed_) {
        btnStablePressed_ = true;
        return true;
    }
    if (!pressed) {
        btnStablePressed_ = false;
    }
    return false;
}

void SensorHal::setLeds(AlertLevel level, bool blinkOn, bool blueOn) {
    switch (level) {
        case AlertLevel::NORMAL:
            gpio_set_level(static_cast<gpio_num_t>(PIN_LED_GREEN_GPIO), 1);
            gpio_set_level(static_cast<gpio_num_t>(PIN_LED_RED_GPIO), 0);
            break;
        case AlertLevel::PRE_ALERT:
            gpio_set_level(static_cast<gpio_num_t>(PIN_LED_GREEN_GPIO), 1);
            gpio_set_level(static_cast<gpio_num_t>(PIN_LED_RED_GPIO), blinkOn ? 1 : 0);
            break;
        case AlertLevel::ALARM:
            gpio_set_level(static_cast<gpio_num_t>(PIN_LED_GREEN_GPIO), 0);
            gpio_set_level(static_cast<gpio_num_t>(PIN_LED_RED_GPIO), 1);
            break;
    }
    gpio_set_level(static_cast<gpio_num_t>(PIN_LED_BLUE_GPIO), blueOn ? 1 : 0);
}
