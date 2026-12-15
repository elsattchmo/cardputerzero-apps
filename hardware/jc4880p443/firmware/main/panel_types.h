/* Local display, touch and power types. The wire protocol lives in cydproto.h. */
#pragma once
#include <stdint.h>

enum { PANEL_ENC_RAW = 0, PANEL_ENC_JPEG = 2 };
typedef struct {
    uint16_t x, y, w, h;
    uint8_t enc, scale;
} panel_blit;

enum { PANEL_MAX_TOUCH = 5 };
enum { PANEL_TOUCH_UP, PANEL_TOUCH_DOWN, PANEL_TOUCH_MOVE };
typedef struct {
    uint8_t id, state;
    uint16_t x, y;
} panel_point;
typedef struct {
    uint8_t n;
    panel_point p[PANEL_MAX_TOUCH];
} panel_touch;

enum { PANEL_PWR_ACTIVE, PANEL_PWR_DIM, PANEL_PWR_SCREEN_OFF, PANEL_PWR_SLEEP };
