# cydproto.h comes from cydscreen (one protocol for the CYD and this board); czlink.h only for the shared
# blit/touch structs (apps/czscreen, being retired).
set(CYDPROTO_DIR ${CMAKE_CURRENT_LIST_DIR}/../../../../apps/cydscreen/firmware/src)
set(CZLINK_DIR ${CMAKE_CURRENT_LIST_DIR}/../../../../apps/czscreen/proto)
idf_component_register(
    SRCS "app_main.c" "cyd.c" "usb_cdc.c" "wifi.c" "display.c" "touch.c" "power.c" "c6ota.c" "ble.c" "blescan.c" "logbuf.c" "sd.c" "gpt.c" "vnc.c" "vncdec.c" "${CZLINK_DIR}/czlink.c"
    INCLUDE_DIRS "." "${CYDPROTO_DIR}" "${CZLINK_DIR}"
    REQUIRES esp_lcd esp_driver_jpeg esp_driver_ledc esp_driver_gpio esp_driver_i2c esp_driver_ppa esp_adc esp_pm
             esp_timer esp_mm app_update esp_driver_sdmmc sdmmc fatfs nvs_flash esp_wifi esp_netif esp_event lwip bt espressif__esp_hosted mbedtls
    EMBED_FILES "../c6/network_adapter-2.13.1.bin")   # the C6's esp_hosted image (README "The C6")
# camera.c (H.264 offload) returns in phase H on cydproto; it is kept, not built.
