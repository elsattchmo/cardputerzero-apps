#pragma once
#include "esp_err.h"
#include "driver/i2c_master.h"
esp_err_t touch_init(i2c_master_bus_handle_t bus);   /* starts a task that reports via link_send_touch() */
