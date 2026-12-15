set(CYDPROTO_DIR ${CMAKE_CURRENT_LIST_DIR}/../../../../apps/cydscreen/firmware/src)
idf_component_register(
    SRCS "app_main.c" "cyd.c" "usb_cdc.c" "wifi.c" "display.c" "touch.c" "power.c" "c6ota.c" "ble.c" "blescan.c" "logbuf.c" "sd.c" "gpt.c" "vnc.c" "vncdec.c"
    INCLUDE_DIRS "." "${CYDPROTO_DIR}"
    REQUIRES esp_driver_uart esp_lcd esp_driver_jpeg esp_driver_ledc esp_driver_gpio esp_driver_i2c esp_driver_ppa esp_adc esp_pm
             esp_timer esp_mm app_update esp_driver_sdmmc sdmmc fatfs nvs_flash esp_wifi esp_netif esp_event lwip bt espressif__esp_hosted mbedtls
    EMBED_FILES "../c6/network_adapter-2.13.1.bin")   # the C6's esp_hosted image (README "The C6")
# camera.c (H.264 offload) returns in phase H on cydproto; it is kept, not built.
if(CONFIG_P4_GROVE_UART)
    target_sources(${COMPONENT_LIB} PRIVATE "grove_uart.c")
endif()
if(CONFIG_P4_SPI_VIDEO)
    target_sources(${COMPONENT_LIB} PRIVATE "spi_video.c")
    target_link_libraries(${COMPONENT_LIB} PRIVATE idf::esp_driver_spi)
endif()
