#include "ble_service.hpp"

#include <cstring>

#include "app_controller.hpp"
#include "esp_log.h"
#include "sdkconfig.h"

#if CONFIG_BT_NIMBLE_ENABLED
#include "host/ble_hs.h"
#include "host/util/util.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"
#include "services/gap/ble_svc_gap.h"
#include "services/gatt/ble_svc_gatt.h"

extern "C" void ble_store_config_init(void);

static const char* TAG = "BLE";
static constexpr const char* BLE_DEVICE_NAME = "ProofBase-ESP32";

static AppController* s_app = nullptr;
static uint8_t s_ownAddrType = 0;
static uint16_t s_connHandle = BLE_HS_CONN_HANDLE_NONE;
static uint16_t s_cfgValHandle = 0;
static uint16_t s_ctrlValHandle = 0;
static uint16_t s_telValHandle = 0;

static const ble_uuid128_t kSvcUuid = BLE_UUID128_INIT(
    0x9e, 0xca, 0xdc, 0x24, 0x0e, 0xe5, 0xa9, 0xe0,
    0x93, 0xf3, 0xa3, 0xb5, 0x01, 0x00, 0x40, 0x7e
);
static const ble_uuid128_t kChrCfgUuid = BLE_UUID128_INIT(
    0x9e, 0xca, 0xdc, 0x24, 0x0e, 0xe5, 0xa9, 0xe0,
    0x93, 0xf3, 0xa3, 0xb5, 0x02, 0x00, 0x40, 0x7e
);
static const ble_uuid128_t kChrCtrlUuid = BLE_UUID128_INIT(
    0x9e, 0xca, 0xdc, 0x24, 0x0e, 0xe5, 0xa9, 0xe0,
    0x93, 0xf3, 0xa3, 0xb5, 0x03, 0x00, 0x40, 0x7e
);
static const ble_uuid128_t kChrTelUuid = BLE_UUID128_INIT(
    0x9e, 0xca, 0xdc, 0x24, 0x0e, 0xe5, 0xa9, 0xe0,
    0x93, 0xf3, 0xa3, 0xb5, 0x04, 0x00, 0x40, 0x7e
);

static struct ble_gatt_chr_def s_chrs[4];
static struct ble_gatt_svc_def s_svcs[2];

static void startAdvertising();

static int readMbufString(struct os_mbuf* om, std::string& out) {
    uint16_t len = OS_MBUF_PKTLEN(om);
    if (len > 240) return BLE_ATT_ERR_INVALID_ATTR_VALUE_LEN;
    char buf[241];
    uint16_t copied = 0;
    int rc = ble_hs_mbuf_to_flat(om, buf, len, &copied);
    if (rc != 0) return BLE_ATT_ERR_UNLIKELY;
    buf[copied] = '\0';
    out.assign(buf, copied);
    return 0;
}

static int gattAccessCb(uint16_t, uint16_t, struct ble_gatt_access_ctxt* ctxt, void*) {
    if (!s_app) return BLE_ATT_ERR_UNLIKELY;

    if (ble_uuid_cmp(ctxt->chr->uuid, &kChrCfgUuid.u) == 0 && ctxt->op == BLE_GATT_ACCESS_OP_WRITE_CHR) {
        std::string payload;
        int rc = readMbufString(ctxt->om, payload);
        if (rc != 0) return rc;
        size_t eq = payload.find('=');
        if (eq == std::string::npos) return BLE_ATT_ERR_INVALID_ATTR_VALUE_LEN;
        s_app->applySetting(payload.substr(0, eq), payload.substr(eq + 1));
        return 0;
    }

    if (ble_uuid_cmp(ctxt->chr->uuid, &kChrCtrlUuid.u) == 0 && ctxt->op == BLE_GATT_ACCESS_OP_WRITE_CHR) {
        std::string cmd;
        int rc = readMbufString(ctxt->om, cmd);
        if (rc != 0) return rc;
        s_app->executeCommand(cmd);
        return 0;
    }

    if (ble_uuid_cmp(ctxt->chr->uuid, &kChrTelUuid.u) == 0 && ctxt->op == BLE_GATT_ACCESS_OP_READ_CHR) {
        std::string tel = s_app->buildTelemetryJson();
        int rc = os_mbuf_append(ctxt->om, tel.data(), tel.size());
        return (rc == 0) ? 0 : BLE_ATT_ERR_INSUFFICIENT_RES;
    }

    return BLE_ATT_ERR_UNLIKELY;
}

static int gapEventCb(struct ble_gap_event* event, void*) {
    switch (event->type) {
        case BLE_GAP_EVENT_CONNECT:
            if (event->connect.status == 0) {
                s_connHandle = event->connect.conn_handle;
                ESP_LOGI(TAG, "Client connected (handle=%u)", s_connHandle);
            } else {
                startAdvertising();
            }
            return 0;
        case BLE_GAP_EVENT_DISCONNECT:
            s_connHandle = BLE_HS_CONN_HANDLE_NONE;
            ESP_LOGI(TAG, "Client disconnected");
            startAdvertising();
            return 0;
        case BLE_GAP_EVENT_ADV_COMPLETE:
            startAdvertising();
            return 0;
        default:
            return 0;
    }
}

static void startAdvertising() {
    struct ble_hs_adv_fields fields = {};
    fields.flags = BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP;
    fields.tx_pwr_lvl_is_present = 1;
    fields.tx_pwr_lvl = BLE_HS_ADV_TX_PWR_LVL_AUTO;
    const char* name = ble_svc_gap_device_name();
    fields.name = reinterpret_cast<const uint8_t*>(name);
    fields.name_len = static_cast<uint8_t>(std::strlen(name));
    fields.name_is_complete = 1;
    if (ble_gap_adv_set_fields(&fields) != 0) {
        ESP_LOGE(TAG, "ble_gap_adv_set_fields failed");
        return;
    }

    struct ble_hs_adv_fields rsp = {};
    rsp.uuids128 = &kSvcUuid;
    rsp.num_uuids128 = 1;
    rsp.uuids128_is_complete = 1;
    if (ble_gap_adv_rsp_set_fields(&rsp) != 0) {
        ESP_LOGE(TAG, "ble_gap_adv_rsp_set_fields failed");
        return;
    }

    struct ble_gap_adv_params adv = {};
    adv.conn_mode = BLE_GAP_CONN_MODE_UND;
    adv.disc_mode = BLE_GAP_DISC_MODE_GEN;
    if (ble_gap_adv_start(s_ownAddrType, nullptr, BLE_HS_FOREVER, &adv, gapEventCb, nullptr) == 0) {
        ESP_LOGI(TAG, "Advertising as '%s'", BLE_DEVICE_NAME);
    }
}

static void onSync() {
    int rc = ble_hs_id_infer_auto(0, &s_ownAddrType);
    if (rc != 0) {
        ESP_LOGE(TAG, "ble_hs_id_infer_auto failed: %d", rc);
        return;
    }
    startAdvertising();
}

static void onReset(int reason) {
    ESP_LOGW(TAG, "NimBLE reset (reason=%d)", reason);
}

static void hostTask(void*) {
    nimble_port_run();
    nimble_port_freertos_deinit();
}

bool bleServiceStart(AppController* app) {
    s_app = app;
    esp_err_t err = nimble_port_init();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "nimble_port_init failed: %s", esp_err_to_name(err));
        return false;
    }

    ble_hs_cfg.reset_cb = onReset;
    ble_hs_cfg.sync_cb = onSync;
    ble_hs_cfg.store_status_cb = ble_store_util_status_rr;

    ble_svc_gap_init();
    ble_svc_gatt_init();
    ble_svc_gap_device_name_set(BLE_DEVICE_NAME);

    std::memset(s_chrs, 0, sizeof(s_chrs));
    s_chrs[0].uuid = &kChrCfgUuid.u;
    s_chrs[0].access_cb = gattAccessCb;
    s_chrs[0].flags = BLE_GATT_CHR_F_WRITE;
    s_chrs[0].val_handle = &s_cfgValHandle;

    s_chrs[1].uuid = &kChrCtrlUuid.u;
    s_chrs[1].access_cb = gattAccessCb;
    s_chrs[1].flags = BLE_GATT_CHR_F_WRITE;
    s_chrs[1].val_handle = &s_ctrlValHandle;

    s_chrs[2].uuid = &kChrTelUuid.u;
    s_chrs[2].access_cb = gattAccessCb;
    s_chrs[2].flags = BLE_GATT_CHR_F_READ | BLE_GATT_CHR_F_NOTIFY;
    s_chrs[2].val_handle = &s_telValHandle;

    std::memset(s_svcs, 0, sizeof(s_svcs));
    s_svcs[0].type = BLE_GATT_SVC_TYPE_PRIMARY;
    s_svcs[0].uuid = &kSvcUuid.u;
    s_svcs[0].characteristics = s_chrs;

    if (ble_gatts_count_cfg(s_svcs) != 0 || ble_gatts_add_svcs(s_svcs) != 0) {
        ESP_LOGE(TAG, "Failed to register GATT service");
        return false;
    }

    ble_store_config_init();
    nimble_port_freertos_init(hostTask);
    return true;
}

bool bleServiceIsConnected() {
    return s_connHandle != BLE_HS_CONN_HANDLE_NONE;
}

void bleServiceNotifyTelemetry(const std::string& jsonPayload) {
    if (s_connHandle == BLE_HS_CONN_HANDLE_NONE || s_telValHandle == 0) return;
    struct os_mbuf* om = ble_hs_mbuf_from_flat(jsonPayload.data(), jsonPayload.size());
    if (om) {
        ble_gatts_notify_custom(s_connHandle, s_telValHandle, om);
    }
}

#else

bool bleServiceStart(AppController*) { return false; }
bool bleServiceIsConnected() { return false; }
void bleServiceNotifyTelemetry(const std::string&) {}

#endif
