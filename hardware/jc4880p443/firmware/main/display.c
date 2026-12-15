#include "display.h"
#include "smooth.h"
#include "board.h"
#include "panel_init.h"
#include "font.h"
#include "power.h"
#include <string.h>
#include "driver/gpio.h"
#include "driver/ledc.h"
#include "driver/jpeg_decode.h"
#include "driver/ppa.h"
#include "esp_cache.h"
#include "esp_heap_caps.h"
#include "esp_ldo_regulator.h"
#include "esp_lcd_mipi_dsi.h"
#include "esp_lcd_panel_ops.h"
#include "esp_lcd_panel_io.h"
#include "esp_lcd_st7701.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

static const char *TAG = "display";
static esp_lcd_panel_handle_t panel;
static uint16_t *fb;                    /* PANEL_W x PANEL_H, in PSRAM, scanned out by DPI */
static int rot = 1, backlight = 0;
static jpeg_decoder_handle_t jdec;
static uint8_t *jbuf; static size_t jbuf_size;
static uint16_t *scratch;               /* JPEG output re-packed to w*h */
static SemaphoreHandle_t jmtx;          /* jdec, jbuf and scratch: the JPEG blits (cyd's mtx) and the cast's task */
static ppa_client_handle_t ppa_srm;
/* The host's picture is drawn into a landscape canvas (row copies, no rotation), then turned (and scaled, under a VIEW)
 * onto the panel by the PPA at display_pic_flush, once per frame: 1:1 the union of the changed rectangles (dx0..dx1,
 * dy0..dy1), under a VIEW the host's vw x vh (centred across the width) scaled whole. */
static uint16_t *canvas;
static uint16_t smooth_line[800];
static int smooth_view;
static int to_canvas, canvas_dirty, dx0, dy0, dx1, dy1, view_w, view_h, view_x0, view_ox, view_oy, view_ow, view_oh;
static float view_sx, view_sy;
static int fb_r0 = PANEL_H, fb_r1;      /* the panel rows the CPU drew into since fb's cache was last written back */
/* fb_lock (recursive): every CPU write into fb, and fb_sync + a PPA pass into fb. The PPA driver invalidates its output
 * rows, and at rotation 1 every panel row also holds key-bar columns: a CPU write between the write-back and the
 * invalidate would be lost. Callers never take cyd's mtx while holding it. */
static SemaphoreHandle_t fb_lock;
void display_lock(void) { xSemaphoreTakeRecursive(fb_lock, portMAX_DELAY); }
void display_unlock(void) { xSemaphoreGiveRecursive(fb_lock); }

static void fb_rows(int r0, int r1)
{
    if (r0 < 0) r0 = 0;
    if (r1 > PANEL_H) r1 = PANEL_H;
    if (r0 >= r1) return;
    if (r0 < fb_r0) fb_r0 = r0;
    if (r1 > fb_r1) fb_r1 = r1;
}

static void fb_drew(int x, int y, int w, int h)   /* a logical rectangle: the panel rows put() maps it to */
{
    switch (rot) {
    case 0: fb_rows(y, y + h); break;
    case 1: fb_rows(x, x + w); break;
    case 2: fb_rows(PANEL_H - y - h, PANEL_H - y); break;
    default: fb_rows(PANEL_H - x - w, PANEL_H - x); break;
    }
}

static void fb_sync(void)   /* only those rows: a status line redrawn each frame no longer writes back all 768 KB */
{
    if (fb_r1 > fb_r0)
        esp_cache_msync(fb + fb_r0 * PANEL_W, (size_t)(fb_r1 - fb_r0) * PANEL_W * 2,
                        ESP_CACHE_MSYNC_FLAG_DIR_C2M | ESP_CACHE_MSYNC_FLAG_UNALIGNED);
    fb_r0 = PANEL_H; fb_r1 = 0;
}

static void mark(int x, int y, int w, int h)   /* the canvas rectangle changed */
{
    if (w <= 0 || h <= 0) return;
    if (!canvas_dirty) { dx0 = x; dy0 = y; dx1 = x + w; dy1 = y + h; canvas_dirty = 1; return; }
    if (x < dx0) dx0 = x;
    if (y < dy0) dy0 = y;
    if (x + w > dx1) dx1 = x + w;
    if (y + h > dy1) dy1 = y + h;
}

static inline void put(int lx, int ly, uint16_t c)
{
    int px, py;
    switch (rot) {
    case 0: px = lx; py = ly; break;
    case 1: px = PANEL_W - 1 - ly; py = lx; break;
    case 2: px = PANEL_W - 1 - lx; py = PANEL_H - 1 - ly; break;
    default: px = ly; py = PANEL_H - 1 - lx; break;
    }
    if ((unsigned)px < PANEL_W && (unsigned)py < PANEL_H) fb[py * PANEL_W + px] = c;
}

void display_phys_to_logical(int px, int py, int *lx, int *ly)
{
    switch (rot) {
    case 0: *lx = px; *ly = py; break;
    case 1: *lx = py; *ly = PANEL_W - 1 - px; break;
    case 2: *lx = PANEL_W - 1 - px; *ly = PANEL_H - 1 - py; break;
    default: *lx = PANEL_H - 1 - py; *ly = px; break;
    }
}

void display_size(int *w, int *h) { *w = (rot & 1) ? PANEL_H : PANEL_W; *h = (rot & 1) ? PANEL_W : PANEL_H; }
void display_set_rotation(int q)
{
    display_lock();
    rot = q & 3; memset(fb, 0, PANEL_W * PANEL_H * 2); fb_rows(0, PANEL_H); display_present();
    display_unlock();
}
int display_rotation(void) { return rot; }

void display_blit(const panel_blit *b, const uint16_t *px)
{
    int s = b->scale ? b->scale : 1;
    if (to_canvas) {   /* the host's picture, as sent: rows into the canvas */
        int lw, lh; display_size(&lw, &lh);
        if (smooth_view) {
            smooth_blit(canvas, smooth_line, b->x, b->y, b->w, b->h, px, 0);
            mark(0, 0, 800, 480);
            return;
        }
        int w = b->x + b->w > lw ? lw - b->x : b->w, h = b->y + b->h > lh ? lh - b->y : b->h;
        for (int y = 0; y < h && w > 0; y++)
            memcpy(canvas + (b->y + y) * lw + b->x, px + y * b->w, w * 2);
        mark(b->x, b->y, w, h);
        return;
    }
    display_lock();
    fb_drew(b->x, b->y, b->w * s, b->h * s);
    if (rot == 0 && s == 1) {   /* fast path: straight row copies */
        for (int y = 0; y < b->h && b->y + y < PANEL_H; y++) {
            int w = b->x + b->w > PANEL_W ? PANEL_W - b->x : b->w;
            if (w > 0) memcpy(fb + (b->y + y) * PANEL_W + b->x, px + y * b->w, w * 2);
        }
        return display_unlock();
    }
    /* TODO(phase 4): hand rotation + scaling to the PPA (2D accelerator) instead of the CPU */
    for (int y = 0; y < b->h; y++)
        for (int x = 0; x < b->w; x++) {
            uint16_t c = px[y * b->w + x];
            for (int dy = 0; dy < s; dy++)
                for (int dx = 0; dx < s; dx++) put(b->x + x * s + dx, b->y + y * s + dy, c);
        }
    display_unlock();
}

esp_err_t display_blit_jpeg_clip(const panel_blit *b, const uint8_t *jpg, size_t n, int rows);
esp_err_t display_blit_jpeg(const panel_blit *b, const uint8_t *jpg, size_t n) { return display_blit_jpeg_clip(b, jpg, n, b->h); }

static esp_err_t jdecode(const uint8_t *jpg, size_t n, int w, int h, int *mx, int *my, uint32_t *out, int *sm)
{   /* under jmtx: a w x h JPEG into jbuf, out bytes; its MCU (mx x my px), which the decoder pads each side up to, and
     * its sample_method (-1 unknown) */
    jpeg_decode_picture_info_t info;
    *mx = *my = 0; *out = 0; *sm = -1;
    if (!jpg || n < 4 || w <= 0 || h <= 0) return ESP_ERR_INVALID_ARG;
    esp_err_t err = jpeg_decoder_get_info(jpg, n, &info);
    if (err != ESP_OK) return err;
    *sm = info.sample_method;
    if (info.width != (uint32_t)w || info.height != (uint32_t)h) return ESP_ERR_INVALID_ARG;
    /* esp_driver_jpeg pads to Y's sampling factors times 8: 4:2:0 16x16, 4:2:2 16x8, 4:4:4 8x8, gray (factor 1) 8x8;
     * display_jpeg_rows refuses an output of any other size */
    *mx = info.sample_method == JPEG_DOWN_SAMPLING_YUV420 || info.sample_method == JPEG_DOWN_SAMPLING_YUV422 ? 16 : 8;
    *my = info.sample_method == JPEG_DOWN_SAMPLING_YUV420 ? 16 : 8;
    size_t need = (size_t)((w + 15) & ~15) * ((h + 15) & ~15) * 2;   /* the most any sampling pads to */
    if (need > jbuf_size) {
        if (jbuf) free(jbuf);
        jpeg_decode_memory_alloc_cfg_t mc = { .buffer_direction = JPEG_DEC_ALLOC_OUTPUT_BUFFER };
        jbuf = jpeg_alloc_decoder_mem(need, &mc, &jbuf_size);
        if (!jbuf) { jbuf_size = 0; return ESP_ERR_NO_MEM; }
    }
    jpeg_decode_cfg_t cfg = { .output_format = JPEG_DECODE_OUT_FORMAT_RGB565, .rgb_order = JPEG_DEC_RGB_ELEMENT_ORDER_BGR, .conv_std = JPEG_YUV_RGB_CONV_STD_BT601 };
    return jpeg_decoder_process(jdec, &cfg, jpg, n, jbuf, jbuf_size, out);
}

esp_err_t display_blit_jpeg_clip(const panel_blit *b, const uint8_t *jpg, size_t n, int rows)
{
    int mx, my, sm; uint32_t out;
    xSemaphoreTake(jmtx, portMAX_DELAY);
    esp_err_t err = jdecode(jpg, n, b->w, b->h, &mx, &my, &out, &sm);
    if (rows > b->h) rows = b->h;
    /* Aligned JPEG rows are already contiguous. Blit them under jmtx. */
    if (err == ESP_OK && to_canvas && out == (uint32_t)b->w * b->h * 2) {
        panel_blit part = *b;
        part.h = (uint16_t)rows;
        display_blit(&part, (const uint16_t *)jbuf);
        xSemaphoreGive(jmtx);
        return ESP_OK;
    }
    if (err == ESP_OK && display_jpeg_rows(scratch, b->w, (const uint16_t *)jbuf, out, mx, my, b->w, b->h, rows))
        err = ESP_ERR_INVALID_SIZE;
    if (err == ESP_OK) {
        panel_blit part = *b; part.h = (uint16_t)rows;
        display_blit(&part, scratch);
    }
    xSemaphoreGive(jmtx);
    return err;
}

esp_err_t display_jpeg_decode(uint8_t *jpg, size_t n, uint16_t *dst, int stride, int w, int h, int quiet)
{
    int mx = 0, my = 0, sm = -1; uint32_t out = 0;
    int o = jpg && n >= 4 ? display_jpeg_sof(jpg, n) : -1;
    int jh = o < 0 ? 0 : jpg[o + 5] << 8 | jpg[o + 6], jw = o < 0 ? 0 : jpg[o + 7] << 8 | jpg[o + 8];
    int nf = o < 0 ? 0 : jpg[o + 9], hv = o < 0 ? 0 : jpg[o + 11];
    esp_err_t err = display_jpeg_fit(jpg, o, w, h) ? ESP_ERR_INVALID_ARG : ESP_OK;
    xSemaphoreTake(jmtx, portMAX_DELAY);
    if (err == ESP_OK) err = jdecode(jpg, n, jpg[o + 7] << 8 | jpg[o + 8], jpg[o + 5] << 8 | jpg[o + 6], &mx, &my, &out, &sm);
    if (err == ESP_OK && display_jpeg_rows(dst, stride, (const uint16_t *)jbuf, out, mx, my, w, h, h)) err = ESP_ERR_INVALID_SIZE;
    xSemaphoreGive(jmtx);
    if (err != ESP_OK && !quiet) {   /* what the decoder was given and gave: the next live test says which rule a server's JPEG broke */
        uint32_t want = mx ? (uint32_t)((w + mx - 1) / mx * mx) * (uint32_t)((h + my - 1) / my * my) * 2 : 0;
        ESP_LOGW(TAG, "cast JPEG refused: rect %dx%d, its header %dx%d (%u bytes, SOF at %d), %d components, sampling 0x%02X "
                 "(sample_method %d), out %u bytes of %u expected (MCU %dx%d): %s", w, h, jw, jh, (unsigned)n, o, nf, hv, sm,
                 (unsigned)out, (unsigned)want, mx, my, esp_err_to_name(err));
    }
    return err;
}

void display_jpeg_trim(void)   /* a cast's big JPEG buffer given back: the blits need at most a screen's */
{
    xSemaphoreTake(jmtx, portMAX_DELAY);
    if (jbuf_size > PANEL_W * PANEL_H * 2) { free(jbuf); jbuf = NULL; jbuf_size = 0; }
    xSemaphoreGive(jmtx);
}

void display_fill(int x, int y, int w, int h, uint16_t c)
{
    if (to_canvas) {
        int lw, lh; display_size(&lw, &lh);
        if (smooth_view) {
            smooth_blit(canvas, smooth_line, x, y, w, h, NULL, c);
            mark(0, 0, 800, 480);
            return;
        }
        for (int j = y; j < y + h && j < lh; j++) for (int i = x; i < x + w && i < lw; i++) canvas[j * lw + i] = c;
        mark(x, y, x + w > lw ? lw - x : w, y + h > lh ? lh - y : h);
        return;
    }
    display_fill_fb(x, y, w, h, c);
}

void display_fill_fb(int x, int y, int w, int h, uint16_t c)
{
    display_lock();
    fb_drew(x, y, w, h);
    for (int j = y; j < y + h; j++) for (int i = x; i < x + w; i++) put(i, j, c);
    display_unlock();
}

static float floor16(float v) { return (float)(int)(v * 16) / 16; }   /* PPA scale steps are 1/16 */

void display_view(int vw, int vh, int zoom, int area_h)
{
    int lw, lh; display_size(&lw, &lh);
    view_h = vh && vw && canvas && ppa_srm ? vh : 0;
    /* A full-panel JPEG follows each Auto size change. Keep the last panel frame
     * visible until that JPEG marks the new canvas dirty. The display worker
     * may still be reading the old canvas after releasing the RX mutex. */
    int hold = view_h && lw == 800 && lh == 480 && area_h == 480 &&
               ((vw == 400 && vh == 240) || (vw == 480 && vh == 288) || (vw == 640 && vh == 384));
    if (hold) display_lock();
    else display_fill(0, 0, lw, area_h, 0);   /* clear borders for other views */
    canvas_dirty = 0;
    smooth_view = view_h == 288 && vw == 480 && lw == 800 && lh == 480 && area_h == 480;
    if (!view_h) return;
    view_w = vw; view_x0 = (lw - vw) / 2;
    view_sx = floor16((float)lw / vw); view_sy = floor16((float)area_h / vh);
    if (zoom) view_sx = view_sy = view_sx < view_sy ? view_sx : view_sy;   /* zoom: same both ways, centred */
    view_ow = (int)(vw * view_sx); view_oh = (int)(vh * view_sy);
    if (smooth_view) {
        view_ow = lw; view_oh = area_h;
        view_sx = view_sy = 1;   /* expanded during the blit, the PPA only rotates */
    }
    view_ox = (lw - view_ow) / 2; view_oy = (area_h - view_oh) / 2;
    memset(canvas, 0, (size_t)lw * lh * 2);
    canvas_dirty = !hold;
    if (hold) display_unlock();
    ESP_LOGI(TAG, "view %dx%d -> %dx%d at %d,%d (x%.4g, y%.4g)", vw, vh, view_ow, view_oh, view_ox, view_oy, view_sx, view_sy);
}

/* source block (x, y, w, h), scaled by sx, sy, onto the panel at logical (ox, oy), turned for rot: one PPA pass that
 * writes fb by DMA. The driver writes the source rows back from the cache and invalidates fb's rows itself. */
void display_put_from(const uint16_t *src, int sw, int sh, const display_pic *pic)
{
    int x = pic->x, y = pic->y, w = pic->w, h = pic->h, ox = pic->ox, oy = pic->oy;
    float sx = pic->sx, sy = pic->sy;
    int ow = (int)(w * sx), oh = (int)(h * sy), px, py;   /* px, py: the output rectangle on the panel (put()'s mapping) */
    if (ow <= 0 || oh <= 0) return;   /* an edge block scaled below one pixel */
    switch (rot) {
    case 0: px = ox; py = oy; break;
    case 1: px = PANEL_W - oy - oh; py = ox; break;
    case 2: px = PANEL_W - ox - ow; py = PANEL_H - oy - oh; break;
    default: px = oy; py = PANEL_H - ox - ow; break;
    }
    display_lock();
    fb_sync();   /* the invalidate would drop the CPU's own drawing in those rows: out it goes first */
    static const ppa_srm_rotation_angle_t ang[4] = {   /* put() turns clockwise; the PPA counter-clockwise */
        PPA_SRM_ROTATION_ANGLE_0, PPA_SRM_ROTATION_ANGLE_270, PPA_SRM_ROTATION_ANGLE_180, PPA_SRM_ROTATION_ANGLE_90 };
    ppa_srm_oper_config_t op = {
        .in = { .buffer = src, .pic_w = (uint32_t)sw, .pic_h = (uint32_t)sh, .block_w = (uint32_t)w,
                .block_h = (uint32_t)h, .block_offset_x = (uint32_t)x, .block_offset_y = (uint32_t)y,
                .srm_cm = PPA_SRM_COLOR_MODE_RGB565 },
        .out = { .buffer = fb, .buffer_size = PANEL_W * PANEL_H * 2, .pic_w = PANEL_W, .pic_h = PANEL_H,
                 .block_offset_x = (uint32_t)px, .block_offset_y = (uint32_t)py, .srm_cm = PPA_SRM_COLOR_MODE_RGB565 },
        .rotation_angle = ang[rot & 3], .scale_x = sx, .scale_y = sy, .mode = PPA_TRANS_MODE_BLOCKING,
    };
    if (ppa_do_scale_rotate_mirror(ppa_srm, &op) != ESP_OK) ESP_LOGW(TAG, "picture: PPA failed");
    display_unlock();
}

int display_view_on(void) { return view_h != 0; }
int display_pic_begin(void) { return to_canvas = canvas && ppa_srm; }   /* without them: straight into fb by the CPU */

static int complete_jpeg;
int display_pic_end(void)
{
    int ready = complete_jpeg;
    complete_jpeg = to_canvas = 0;
    return ready;
}

int display_pic_take(int area_h, display_pic *p, int *y0, int *y1)
{
    if (!canvas_dirty) return 0;
    canvas_dirty = 0;
    if (view_h) {
        if (smooth_view) {
            *p = (display_pic){ 0, 0, 800, 480, 0, 0, 1, 1 };
            *y0 = 0; *y1 = 480;
            return 1;
        }
        *p = (display_pic){ view_x0, 0, view_w, view_h, view_ox, view_oy, view_sx, view_sy };
        *y0 = view_oy; *y1 = view_oy + view_oh;
        return 1;
    }
    if (dy1 > area_h) dy1 = area_h;   /* never over the key bar */
    if (dy0 >= dy1) return 0;
    *p = (display_pic){ dx0, dy0, dx1 - dx0, dy1 - dy0, dx0, dy0, 1, 1 };   /* the driver writes back only these canvas rows */
    *y0 = dy0; *y1 = dy1;
    return 1;
}

void display_pic_copy(uint16_t *dst, const display_pic *p)
{
    int lw, lh; display_size(&lw, &lh);
    for (int j = 0; j < p->h; j++)
        memcpy(dst + j*p->w, canvas + (j+p->y)*lw + p->x, 2*p->w);
}

void display_pic_put(const display_pic *p) { int lw, lh; display_size(&lw, &lh); display_put_from(canvas, lw, lh, p); }

void display_present(void)   /* the PPA writes fb by DMA: only the CPU's own drawing needs writing back */
{
    /* TODO(phase 4): double-buffer to avoid tearing */
    display_lock();
    fb_sync();
    display_unlock();
}

void display_backlight(int pct, int fade_ms)
{
    if (pct < 0) pct = 0;
    if (pct > 100) pct = 100;
    backlight = pct;
    uint32_t duty = (uint32_t)pct * 1023 / 100;
    if (fade_ms > 0) {
        ledc_set_fade_with_time(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0, duty, fade_ms);
        ledc_fade_start(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0, LEDC_FADE_NO_WAIT);
    } else {
        ledc_set_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0, duty);
        ledc_update_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0);
    }
}
int display_backlight_get(void) { return backlight; }

void display_splash(uint32_t t)
{
    int w, h; display_size(&w, &h);
    static const uint16_t bars[] = { 0xF800, 0x07E0, 0x001F, 0xFFE0, 0x07FF, 0xF81F, 0xFFFF, 0x8410 };
    for (int i = 0; i < 8; i++) display_fill(i * w / 8, 0, w / 8, h - 40, bars[i]);
    display_fill(0, h - 40, w, 40, 0);
    int x = (int)(t % (uint32_t)(w - 40));
    display_fill(x, h - 30, 40, 20, 0xFD20);   /* moving block: "waiting for CardputerZero" */
    display_present();
}

esp_err_t display_init(void)
{
    fb_lock = xSemaphoreCreateRecursiveMutex();
    jmtx = xSemaphoreCreateMutex();
    esp_ldo_channel_handle_t ldo = NULL;
    esp_ldo_channel_config_t lc = { .chan_id = DSI_PHY_LDO_CHAN, .voltage_mv = DSI_PHY_LDO_MV };
    ESP_ERROR_CHECK(esp_ldo_acquire_channel(&lc, &ldo));

    ledc_timer_config_t tc = { .speed_mode = LEDC_LOW_SPEED_MODE, .duty_resolution = LEDC_TIMER_10_BIT, .timer_num = LEDC_TIMER_0, .freq_hz = 1000, .clk_cfg = LEDC_AUTO_CLK };   /* the MP3202 EN takes slow PWM only: at 20 kHz it never started (dark) */
    ESP_ERROR_CHECK(ledc_timer_config(&tc));
    ledc_channel_config_t cc = { .gpio_num = PIN_LCD_BL, .speed_mode = LEDC_LOW_SPEED_MODE, .channel = LEDC_CHANNEL_0, .timer_sel = LEDC_TIMER_0, .duty = 0 };
    ESP_ERROR_CHECK(ledc_channel_config(&cc));
    ledc_fade_func_install(0);

    esp_lcd_dsi_bus_handle_t bus;
    esp_lcd_dsi_bus_config_t bc = { .bus_id = 0, .num_data_lanes = DSI_LANES, .phy_clk_src = 0, .lane_bit_rate_mbps = DSI_LANE_MBPS };
    ESP_ERROR_CHECK(esp_lcd_new_dsi_bus(&bc, &bus));
    esp_lcd_panel_io_handle_t io;
    esp_lcd_dbi_io_config_t ic = { .virtual_channel = 0, .lcd_cmd_bits = 8, .lcd_param_bits = 8 };
    ESP_ERROR_CHECK(esp_lcd_new_panel_io_dbi(bus, &ic, &io));

    esp_lcd_dpi_panel_config_t dpi = {
        .dpi_clk_src = MIPI_DSI_DPI_CLK_SRC_DEFAULT, .dpi_clock_freq_mhz = DPI_CLK_MHZ, .virtual_channel = 0,
        .pixel_format = LCD_COLOR_PIXEL_FORMAT_RGB565, .num_fbs = 1,
        .video_timing = { .h_size = PANEL_W, .v_size = PANEL_H, .hsync_pulse_width = DPI_HSYNC_PW, .hsync_back_porch = DPI_HBP,
                          .hsync_front_porch = DPI_HFP, .vsync_pulse_width = DPI_VSYNC_PW, .vsync_back_porch = DPI_VBP, .vsync_front_porch = DPI_VFP },
        .flags.use_dma2d = true,
    };
    /* Manual bring-up, as the board's factory firmware does it: the esp_lcd_st7701 driver left this panel dark
     * (backlight on, no picture). Reset, Guition's table straight over DBI, then start the DPI video stream. */
    ESP_ERROR_CHECK(esp_lcd_new_panel_dpi(bus, &dpi, &panel));
    gpio_config_t rg = { .pin_bit_mask = 1ULL << PIN_LCD_RST, .mode = GPIO_MODE_OUTPUT };
    gpio_config(&rg);
    gpio_set_level(PIN_LCD_RST, 0); vTaskDelay(pdMS_TO_TICKS(20));
    gpio_set_level(PIN_LCD_RST, 1); vTaskDelay(pdMS_TO_TICKS(120));
    for (size_t i = 0; i < sizeof panel_init_cmds / sizeof panel_init_cmds[0]; i++) {
        const st7701_lcd_init_cmd_t *c = &panel_init_cmds[i];
        if (esp_lcd_panel_io_tx_param(io, c->cmd, c->data, c->data_bytes)) ESP_LOGW(TAG, "panel cmd %02x failed", c->cmd);
        if (c->delay_ms) vTaskDelay(pdMS_TO_TICKS(c->delay_ms));
    }
    ESP_ERROR_CHECK(esp_lcd_panel_init(panel));
    ESP_ERROR_CHECK(esp_lcd_dpi_panel_get_frame_buffer(panel, 1, (void **)&fb));
    memset(fb, 0, PANEL_W * PANEL_H * 2);
    fb_rows(0, PANEL_H);
    display_present();

    jpeg_decode_engine_cfg_t jc = { .intr_priority = 0, .timeout_ms = 100 };
    ESP_ERROR_CHECK(jpeg_new_decoder_engine(&jc, &jdec));
    scratch = heap_caps_malloc(PANEL_W * PANEL_H * 2, MALLOC_CAP_SPIRAM);
    canvas = heap_caps_calloc(PANEL_W * PANEL_H, 2, MALLOC_CAP_SPIRAM);   /* the host's picture, landscape */

    ppa_client_config_t pcfg = { .oper_type = PPA_OPERATION_SRM };
    if (ppa_register_client(&pcfg, &ppa_srm) != ESP_OK) ppa_srm = NULL;
    display_backlight(POWER_BOOT_BL * 100 / 255, 400);   /* fades up from dark, dim (the CYD's boot level) */
    ESP_LOGI(TAG, "panel up: %dx%d, rotation %d", PANEL_W, PANEL_H, rot * 90);
    return ESP_OK;
}

void display_preview_yuv420(const void *yuv, int w, int h)
{
    if (!ppa_srm) return;
    int lw, lh; display_size(&lw, &lh);
    float sx = (float)lw / w, sy = (float)lh / h, sc = sx < sy ? sx : sy;
    sc = (float)((int)(sc * 16)) / 16;   /* PPA scale steps are 1/16 */
    int ow = (int)(w * sc), oh = (int)(h * sc);
    if (rot & 1) { int t = ow; ow = oh; oh = t; }   /* size on the physical (portrait) panel */
    display_lock();
    fb_sync();
    static const ppa_srm_rotation_angle_t ang[4] = {   /* put() turns clockwise; the PPA counter-clockwise */
        PPA_SRM_ROTATION_ANGLE_0, PPA_SRM_ROTATION_ANGLE_270, PPA_SRM_ROTATION_ANGLE_180, PPA_SRM_ROTATION_ANGLE_90 };
    ppa_srm_oper_config_t op = {
        .in = { .buffer = yuv, .pic_w = (uint32_t)w, .pic_h = (uint32_t)h, .block_w = (uint32_t)w, .block_h = (uint32_t)h,
                .block_offset_x = 0, .block_offset_y = 0, .srm_cm = PPA_SRM_COLOR_MODE_YUV420,
                .yuv_range = PPA_COLOR_RANGE_FULL, .yuv_std = PPA_COLOR_CONV_STD_RGB_YUV_BT601 },   /* (?) tune at bring-up */
        .out = { .buffer = fb, .buffer_size = PANEL_W * PANEL_H * 2, .pic_w = PANEL_W, .pic_h = PANEL_H,
                 .block_offset_x = (uint32_t)((PANEL_W - ow) / 2), .block_offset_y = (uint32_t)((PANEL_H - oh) / 2),
                 .srm_cm = PPA_SRM_COLOR_MODE_RGB565 },
        .rotation_angle = ang[rot & 3], .scale_x = sc, .scale_y = sc, .mode = PPA_TRANS_MODE_BLOCKING,
    };
    ppa_do_scale_rotate_mirror(ppa_srm, &op);   /* DMA writes straight into the scanned-out framebuffer */
    display_unlock();
}

static uint16_t blend565(uint16_t bg, uint16_t fg, unsigned a)   /* a 0..15 */
{
    unsigned r = ((bg >> 11) * (15 - a) + (fg >> 11) * a) / 15;
    unsigned g = (((bg >> 5) & 63) * (15 - a) + ((fg >> 5) & 63) * a) / 15;
    unsigned b = ((bg & 31) * (15 - a) + (fg & 31) * a) / 15;
    return (uint16_t)(r << 11 | g << 5 | b);
}

int display_text_width(const char *s)
{
    int w = 0;
    for (; *s; s++) {
        int c = (unsigned char)*s;
        if (c < FONT_FIRST || c > FONT_LAST) c = '?';
        w += font_glyph[c - FONT_FIRST].w;
    }
    return w;
}

int display_text(int x, int y, const char *s, uint16_t fg, uint16_t bg)
{
    int x0 = x;
    display_lock();
    for (; *s; s++) {
        int c = (unsigned char)*s;
        if (c < FONT_FIRST || c > FONT_LAST) c = '?';
        int w = font_glyph[c - FONT_FIRST].w;
        const uint8_t *d = font_data + font_glyph[c - FONT_FIRST].off;
        for (int i = 0; i < w * FONT_H; i++) {
            unsigned a = (i & 1) ? d[i >> 1] & 15 : d[i >> 1] >> 4;
            put(x + i % w, y + i / w, a ? blend565(bg, fg, a) : bg);
        }
        x += w;
    }
    fb_drew(x0, y, x - x0, FONT_H);
    display_unlock();
    return x;
}

void display_triangle(int x0, int y0, int x1, int y1, int x2, int y2, uint16_t c)
{
    int minx = x0 < x1 ? (x0 < x2 ? x0 : x2) : (x1 < x2 ? x1 : x2), maxx = x0 > x1 ? (x0 > x2 ? x0 : x2) : (x1 > x2 ? x1 : x2);
    int miny = y0 < y1 ? (y0 < y2 ? y0 : y2) : (y1 < y2 ? y1 : y2), maxy = y0 > y1 ? (y0 > y2 ? y0 : y2) : (y1 > y2 ? y1 : y2);
    display_lock();
    for (int y = miny; y <= maxy; y++)
        for (int x = minx; x <= maxx; x++) {
            int e0 = (x1 - x0) * (y - y0) - (y1 - y0) * (x - x0);
            int e1 = (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1);
            int e2 = (x0 - x2) * (y - y2) - (y0 - y2) * (x - x2);
            if ((e0 >= 0 && e1 >= 0 && e2 >= 0) || (e0 <= 0 && e1 <= 0 && e2 <= 0)) put(x, y, c);
        }
    fb_drew(minx, miny, maxx - minx + 1, maxy - miny + 1);
    display_unlock();
}

esp_err_t display_jpeg_at(int x, int y, const uint8_t *jpg, size_t n, int max_y)
{
    jpeg_decode_picture_info_t info;
    if (jpeg_decoder_get_info(jpg, n, &info) != ESP_OK || !info.width || !info.height) return ESP_ERR_INVALID_ARG;
    int lw, lh; display_size(&lw, &lh);
    /* Hosts through 0.29.2 placed reduced full-view JPEGs at the origin. */
    if (to_canvas && view_h && !x && !y && info.width == view_w && info.height >= view_h)
        x = view_x0;
    if (x + (int)info.width > lw || y >= max_y) return ESP_ERR_INVALID_SIZE;
    panel_blit b = { (uint16_t)x, (uint16_t)y, (uint16_t)info.width, (uint16_t)info.height, PANEL_ENC_JPEG, 1 };
    if (y + b.h > max_y) b.h = (uint16_t)(max_y - y);   /* rows past the picture area are not drawn */
    panel_blit full = b; full.h = (uint16_t)info.height;
    esp_err_t err = display_blit_jpeg_clip(&full, jpg, n, b.h);
    if (err == ESP_OK && to_canvas && !y && x == (view_h ? view_x0 : 0) &&
        b.w == (view_h ? view_w : lw) && b.h >= (view_h ? view_h : max_y))
        complete_jpeg = 1;
    return err;
}
