cmake_minimum_required(VERSION 3.16)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
# The vendor bulk interface in TinyUSB's unbuffered mode: one OUT transfer is 16 KB (32 packets) instead of one 512-byte
# packet (esp_tinyusb fixes the buffered FIFO at 512), the received transfer handed to tud_vendor_rx_cb as it is.
# usb_cdc.c arms the OUT transfers itself, into its own ring of 16 KB buffers (firmware 1.0.7), so the class's own
# receive buffer is never used: RX_EPSIZE keeps it at one packet. Measured 43.7 MB/s (spike/usb-speed) against CDC's 9.7.
idf_build_set_property(COMPILE_DEFINITIONS "CFG_TUD_VENDOR_TXRX_BUFFERED=0" APPEND)
idf_build_set_property(COMPILE_DEFINITIONS "CFG_TUD_VENDOR_RX_NEED_ZLP=1" APPEND)
idf_build_set_property(COMPILE_DEFINITIONS "CFG_TUD_VENDOR_RX_EPSIZE=512" APPEND)
idf_build_set_property(COMPILE_DEFINITIONS "CFG_TUD_VENDOR_RX_MANUAL_XFER=1" APPEND)
project(cydscreen_p4)
