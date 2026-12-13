/* Camera offload: MIPI-CSI sensor -> ISP (YUV420) -> hardware H.264 -> host, with an optional
 * live preview on the panel through the PPA. The CPU only moves buffer pointers. */
#pragma once
#include "esp_err.h"
#include "driver/i2c_master.h"
#include "czlink.h"

esp_err_t camera_init(i2c_master_bus_handle_t i2c);   /* probes the sensor; OK even if none is fitted */
int  camera_present(void);
void camera_start(const czl_video_start *req, czl_video_info *info);   /* fills info (status, real mode) */
void camera_stop(void);
int  camera_previewing(void);
