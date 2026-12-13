/* The microSD card (SDMMC slot 0, 4-bit, powered by the P4's LDO channel 4): cydproto's SD_GET / SD_MODE, and the
 * USB mass-storage interface (usb_cdc.c's descriptor, interface 3) that hands the card to the host in mode cp0.
 * Modes (saved in NVS "cydsd", applied at boot): board (mounted here: FatFs, read-only use, size and free space), cp0
 * (unmounted here, the host's USB drive), off (slot 0 released and the card unpowered: safe to swap). The MSC interface
 * is always in the descriptor and reports "medium not present" unless in cp0 with a card, so a mode change never
 * re-enumerates USB (the picture link stays up). No card-detect pin: SD_GET re-probes, and in cp0 so does the host's
 * TEST UNIT READY (at most once a second). One task (sd_task) does every card access in order: probes, mode changes
 * and the host's reads and writes (TinyUSB hands those over asynchronously, so its task never waits on the card). */
#include "cyd.h"
#include "cydproto.h"
#include <string.h>
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "esp_heap_caps.h"
#include "driver/sdmmc_host.h"
#include "sd_pwr_ctrl_by_on_chip_ldo.h"
#include "sdmmc_cmd.h"
#include "nvs.h"
#include "ff.h"
#include "diskio_impl.h"
#include "diskio_sdmmc.h"
#include "tusb.h"
#include "gpt.h"

static const char *TAG = "sd";
#define SD_SLOT 0
#define SD_LDO_CHAN 4   /* the card's power: without it, init fails with 0x107 */

enum { Q_PROBE, Q_MODE };
typedef struct { uint8_t op, mode; } ctl_t;
typedef struct { uint8_t write; uint32_t lba, count; void *buf; } io_t;

static QueueHandle_t ctlq, ioq;   /* ioq: the host's one outstanding read or write (TinyUSB has at most one) */
static QueueSetHandle_t qset;
static SemaphoreHandle_t lock;    /* the reported state below: cyd.c reads it from the link's task */
static SemaphoreHandle_t bus;     /* the SDMMC host's slot (re)initialisation: ours and esp_hosted's (sd_bus_lock) */
static int state = CYD_SD_NONE, fs_type, sd_link = -1;
static uint64_t size, free_b;
static char err[32];
static volatile int shared, mode, unit_attention;   /* the MSC callbacks read them (TinyUSB's task) */
static volatile int64_t probe_at;                    /* the last TEST UNIT READY probe (us) */
static int64_t power_at = INT64_MIN / 2;              /* the last power-on attempt (us): a failed slot retries */
#define RETRY_US 5000000                              /* at most this often on SD_GET */
static sdmmc_host_t host = SDMMC_HOST_DEFAULT();
static sdmmc_card_t card;
static sd_pwr_ctrl_handle_t pwr;
static int powered, have_card, fs_type_sent;   /* have_card: initialised (state MOUNTED, SHARED or ERROR) */
static BYTE pdrv = FF_DRV_NOT_USED;
static FATFS fat;

uint16_t sd_info(uint8_t *a)   /* SD_INFO payload, at most 18 + 31 bytes */
{
    xSemaphoreTake(lock, portMAX_DELAY);
    a[0] = (uint8_t)state; a[1] = (uint8_t)fs_type;
    memcpy(a + 2, &size, 8); memcpy(a + 10, &free_b, 8);
    size_t n = state == CYD_SD_ERROR ? strlen(err) : 0;
    memcpy(a + 18, err, n);
    xSemaphoreGive(lock);
    return (uint16_t)(18 + n);
}

/* sd_task: the new state (fs: -1 keeps the last one known), sent unasked if it changed */
static void set_state(int st, int fs, uint64_t fr, const char *why)
{
    xSemaphoreTake(lock, portMAX_DELAY);
    if (fs >= 0) fs_type = fs;
    if (!have_card) fs_type = 0;
    uint64_t sz = have_card ? (uint64_t)card.csd.capacity * card.csd.sector_size : 0;
    int changed = st != state || fs_type != fs_type_sent || sz != size || fr != free_b || strcmp(why ? why : "", err);
    state = st; fs_type_sent = fs_type; size = sz; free_b = fr;
    snprintf(err, sizeof err, "%s", why ? why : "");
    int l = sd_link;
    xSemaphoreGive(lock);
    if (changed) ESP_LOGI(TAG, "card: state %d %s", st, err);
    if (changed && l >= 0) { uint8_t a[64]; cyd_send_unasked(l, CYD_SD_INFO, a, sd_info(a)); }
}

static void unmount(void)
{
    if (pdrv == FF_DRV_NOT_USED) return;
    char drv[3] = { (char)('0' + pdrv), ':', 0 };
    f_mount(NULL, drv, 0);
    ff_diskio_unregister(pdrv);
    pdrv = FF_DRV_NOT_USED;
}

/* A GPT card (FatFs here can't read GPT): its FAT partition, which FatFs then sees as a whole unpartitioned volume */
static uint32_t part_lba, part_n;
static DSTATUS part_init(BYTE d) { (void)d; return 0; }
static DRESULT part_read(BYTE d, BYTE *b, uint32_t s, unsigned n)
{
    (void)d;
    return s < part_n && n <= part_n - s && sdmmc_read_sectors(&card, b, part_lba + s, n) == ESP_OK ? RES_OK : RES_ERROR;
}
static DRESULT part_write(BYTE d, const BYTE *b, uint32_t s, unsigned n)
{
    (void)d;
    return s < part_n && n <= part_n - s && sdmmc_write_sectors(&card, b, part_lba + s, n) == ESP_OK ? RES_OK : RES_ERROR;
}
static DRESULT part_ioctl(BYTE d, BYTE cmd, void *b)
{
    (void)d;
    switch (cmd) {
    case CTRL_SYNC: return RES_OK;
    case GET_SECTOR_COUNT: *(DWORD *)b = part_n; return RES_OK;
    case GET_SECTOR_SIZE: *(WORD *)b = (WORD)card.csd.sector_size; return RES_OK;
    }
    return RES_ERROR;   /* no trim: the card's own driver would take the LBA as the card's, not the partition's */
}
static const ff_diskio_impl_t part_impl = { .init = part_init, .status = part_init, .read = part_read, .write = part_write, .ioctl = part_ioctl };
static int gpt_read(uint32_t lba, uint8_t *b) { return sdmmc_read_sectors(&card, b, lba, 1) != ESP_OK; }

static void mount(void)   /* the card is ours: FatFs, then the free space (the first f_getfree may scan the FAT) */
{
    if (ff_diskio_get_drive(&pdrv) != ESP_OK || pdrv == FF_DRV_NOT_USED) { pdrv = FF_DRV_NOT_USED; return set_state(CYD_SD_ERROR, -1, 0, "no FatFs drive free"); }
    ff_diskio_register_sdmmc(pdrv, &card);
    char drv[3] = { (char)('0' + pdrv), ':', 0 };
    FATFS *f;
    DWORD nclst;
    FRESULT r = f_mount(&fat, drv, 1);
    uint8_t *b0 = NULL;
    if (r == FR_NO_FILESYSTEM && card.csd.sector_size == 512 &&   /* MBR and superfloppy cards mount above: try GPT */
        (b0 = heap_caps_aligned_alloc(64, 512, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL)) &&
        gpt_find(b0, gpt_read, (uint32_t)card.csd.capacity, &part_lba, &part_n) == 0) {
        ESP_LOGI(TAG, "GPT: FAT partition at LBA %u, %u sectors", (unsigned)part_lba, (unsigned)part_n);
        f_mount(NULL, drv, 0);
        ff_diskio_register(pdrv, &part_impl);
        r = f_mount(&fat, drv, 1);
    }
    if (r == FR_OK) r = f_getfree(drv, &nclst, &f);
    if (r != FR_OK) {
        if (!b0) b0 = heap_caps_aligned_alloc(64, 512, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);   /* what the card says, for the log */
        if (b0 && sdmmc_read_sectors(&card, b0, 0, 1) == ESP_OK) {
            uint32_t lba; memcpy(&lba, b0 + 454, 4);
            ESP_LOGW(TAG, "mount: FRESULT %d; sector 0: sig %02X%02X, part1 type %02X at LBA %u; jmp %02X '%.8s'", (int)r,
                     b0[510], b0[511], b0[450], (unsigned)lba, b0[0], (const char *)b0 + 3);
            if (lba && sdmmc_read_sectors(&card, b0, lba, 1) == ESP_OK)
                ESP_LOGW(TAG, "mount: part1 boot: sig %02X%02X, bytes/sector %u, fs '%.8s'", b0[510], b0[511],
                         (unsigned)(b0[11] | b0[12] << 8), (const char *)b0 + 82);
        } else ESP_LOGW(TAG, "mount: FRESULT %d; sector 0 unreadable", (int)r);
        free(b0);
        unmount();
        return set_state(CYD_SD_ERROR, CYD_FS_NONE, 0, r == FR_NO_FILESYSTEM ? "no FAT filesystem" : "mount failed");
    }
#if FF_MAX_SS != FF_MIN_SS
    uint32_t ss = fat.ssize;
#else
    uint32_t ss = FF_MAX_SS;
#endif
    free(b0);
    set_state(CYD_SD_MOUNTED, fat.fs_type, (uint64_t)nclst * fat.csize * ss, NULL);
}

static void take_side(void)   /* a card is in: the host's in mode cp0, else mounted here */
{
    if (mode == CYD_SD_MODE_CP0) { unmount(); unit_attention = 1; shared = 1; set_state(CYD_SD_SHARED, -1, 0, NULL); }
    else { shared = 0; mount(); }
}

static void drop_card(void)
{
    shared = 0;
    unmount();
    have_card = 0;
}

static void probe(void)
{
    if (!powered) return;
    if (have_card && sdmmc_get_status(&card) == ESP_OK) return;   /* still there */
    if (have_card) { drop_card(); ESP_LOGI(TAG, "card removed"); }
    if (sdmmc_card_init(&host, &card) != ESP_OK) return set_state(CYD_SD_NONE, -1, 0, NULL);
    have_card = 1;
    ESP_LOGI(TAG, "card: %s, %llu MB", card.cid.name, (unsigned long long)((uint64_t)card.csd.capacity * card.csd.sector_size >> 20));
    take_side();
}

/* Slot 0 and the card's power. The host itself is esp_hosted's too (slot 1, the C6): sdmmc_host_init is a no-op when
 * it is up, and the slot-scoped deinit leaves it to whichever slot is still in use. */
static esp_err_t power_on(void)
{
    sd_pwr_ctrl_ldo_config_t ldo = { .ldo_chan_id = SD_LDO_CHAN };
    esp_err_t e = sd_pwr_ctrl_new_on_chip_ldo(&ldo, &pwr);
    if (e != ESP_OK) return e;
    host.slot = SD_SLOT;
    host.pwr_ctrl_handle = pwr;
    sdmmc_slot_config_t slot = SDMMC_SLOT_CONFIG_DEFAULT();   /* the P4's slot 0 pins: CLK 43, CMD 44, D0-D3 39-42 */
    slot.width = 4;
    e = sdmmc_host_init();
    if (e == ESP_OK) e = sdmmc_host_init_slot(SD_SLOT, &slot);
    if (e != ESP_OK) { sd_pwr_ctrl_del_on_chip_ldo(pwr); pwr = NULL; return e; }
    powered = 1;
    return ESP_OK;
}

static void power_off(void)   /* the card unmounted and unpowered: safe to take out */
{
    if (!powered) return;
    drop_card();
    sdmmc_host_deinit_slot(SD_SLOT);
    sd_pwr_ctrl_del_on_chip_ldo(pwr);   /* the last user of LDO channel 4: it goes off */
    pwr = NULL;
    powered = 0;
}

static void apply(void)
{
    if (mode == CYD_SD_MODE_OFF) { power_off(); return set_state(CYD_SD_OFF, -1, 0, NULL); }
    if (!powered) {
        power_at = esp_timer_get_time();
        esp_err_t e = power_on();
        if (e != ESP_OK) {
            ESP_LOGE(TAG, "SDMMC slot %d: %s", SD_SLOT, esp_err_to_name(e));
            return set_state(CYD_SD_ERROR, -1, 0, "slot failed to start");
        }
    }
    if (have_card && (mode == CYD_SD_MODE_CP0) != shared) take_side();
    else probe();
}

static void save_mode(int m)
{
    nvs_handle_t h;
    esp_err_t e = nvs_open("cydsd", NVS_READWRITE, &h);
    if (e == ESP_OK) {
        e = nvs_set_u8(h, "mode", (uint8_t)m);
        if (e == ESP_OK) e = nvs_commit(h);
        nvs_close(h);
    }
    if (e != ESP_OK) ESP_LOGE(TAG, "mode not saved (%s)", esp_err_to_name(e));
}

static void sd_task(void *arg)
{
    (void)arg;
    xSemaphoreTake(bus, portMAX_DELAY);
    apply();   /* the saved mode, before any link */
    xSemaphoreGive(bus);
    for (;;) {
        QueueSetMemberHandle_t from = xQueueSelectFromSet(qset, portMAX_DELAY);
        xSemaphoreTake(bus, portMAX_DELAY);   /* no esp_hosted slot (re)init meanwhile */
        if (from == ioq) {   /* the host's read or write: only while shared (a mode change queued before it wins) */
            io_t r;
            xQueueReceive(ioq, &r, 0);
            esp_err_t e = !shared ? ESP_ERR_INVALID_STATE : r.write ? sdmmc_write_sectors(&card, r.buf, r.lba, r.count)
                                                                    : sdmmc_read_sectors(&card, r.buf, r.lba, r.count);
            if (e != ESP_OK) ESP_LOGW(TAG, "%s at %u: %s", r.write ? "write" : "read", (unsigned)r.lba, esp_err_to_name(e));
            tud_msc_async_io_done(e == ESP_OK ? (int32_t)(r.count * card.csd.sector_size) : -1, false);
        } else {
            ctl_t c;
            xQueueReceive(ctlq, &c, 0);
            if (c.op == Q_PROBE) {   /* a slot that failed to start: tried again, at most every 5 s */
                if (powered || mode == CYD_SD_MODE_OFF) probe();
                else if (esp_timer_get_time() - power_at >= RETRY_US) apply();
            } else {   /* the same mode again also retries a failed slot (and re-probes) */
                if (c.mode != mode) { mode = c.mode; save_mode(mode); }
                apply();
            }
        }
        xSemaphoreGive(bus);
    }
}

/* esp_hosted (c6ota.c) takes this around its SDIO init and deinit, so sd_task's card I/O and slot changes never run
 * while slot 1 is being set up or torn down */
void sd_bus_lock(void) { if (bus) xSemaphoreTake(bus, portMAX_DELAY); }
void sd_bus_unlock(void) { if (bus) xSemaphoreGive(bus); }

/* cyd.c (the link's task): the answer is the state now; the re-probe may send a newer one */
void sd_get(int l)
{
    xSemaphoreTake(lock, portMAX_DELAY); sd_link = l; xSemaphoreGive(lock);
    ctl_t c = { .op = Q_PROBE };
    xQueueSend(ctlq, &c, 0);   /* a full queue already has work that ends in an SD_INFO if anything changed */
}

void sd_mode(int l, int m)
{
    xSemaphoreTake(lock, portMAX_DELAY); sd_link = l; xSemaphoreGive(lock);
    ctl_t c = { .op = Q_MODE, .mode = (uint8_t)m };
    /* bounded: sd_task may wait on the bus for esp_hosted (re)initialising slot 1, and the link's task mustn't hang */
    if (xQueueSend(ctlq, &c, pdMS_TO_TICKS(500)) != pdTRUE) ESP_LOGW(TAG, "SD_MODE %d dropped: the card's task is busy", m);
}

int sd_caps(void) { return ctlq != NULL; }

void sd_start(void)   /* before the C6 and USB: the saved mode, then the task applies it */
{
    nvs_handle_t h;
    uint8_t m = CYD_SD_MODE_BOARD;
    if (nvs_open("cydsd", NVS_READONLY, &h) == ESP_OK) { nvs_get_u8(h, "mode", &m); nvs_close(h); }
    mode = m <= CYD_SD_MODE_OFF ? m : CYD_SD_MODE_BOARD;
    lock = xSemaphoreCreateMutex();
    bus = xSemaphoreCreateMutex();
    QueueHandle_t c = xQueueCreate(4, sizeof(ctl_t)), io = xQueueCreate(1, sizeof(io_t));
    qset = xQueueCreateSet(4 + 1);
    if (!lock || !bus || !c || !io || !qset || xQueueAddToSet(c, qset) != pdPASS || xQueueAddToSet(io, qset) != pdPASS ||
        xTaskCreate(sd_task, "sd", 4096, NULL, 4, NULL) != pdPASS) {
        ESP_LOGE(TAG, "no SD card support: out of memory");
        return;
    }
    ioq = io;
    ctlq = c;   /* last: sd_caps() */
    ESP_LOGI(TAG, "mode %d", mode);
}

/* ---- TinyUSB MSC: one LUN, the card in mode cp0 ---- */
void tud_msc_inquiry_cb(uint8_t lun, uint8_t vid[8], uint8_t pid[16], uint8_t rev[4])
{
    (void)lun;
    memcpy(vid, "cydscrn ", 8);
    memcpy(pid, "P4 microSD      ", 16);
    memcpy(rev, "1.0 ", 4);
}

bool tud_msc_test_unit_ready_cb(uint8_t lun)
{
    int64_t now = esp_timer_get_time();
    if (mode == CYD_SD_MODE_CP0 && ctlq && now - probe_at > 1000000) {   /* a card taken out or put in comes back */
        probe_at = now;
        ctl_t c = { .op = Q_PROBE };
        xQueueSend(ctlq, &c, 0);
    }
    if (!shared) { tud_msc_set_sense(lun, SCSI_SENSE_NOT_READY, 0x3A, 0x00); return false; }   /* medium not present */
    if (unit_attention) {   /* not ready -> ready: the host re-reads the size and the partitions */
        unit_attention = 0;
        tud_msc_set_sense(lun, SCSI_SENSE_UNIT_ATTENTION, 0x28, 0x00);
        return false;
    }
    return true;
}

void tud_msc_capacity_cb(uint8_t lun, uint32_t *count, uint16_t *bsize)
{
    (void)lun;
    *count = shared ? (uint32_t)card.csd.capacity : 0;   /* 0: TinyUSB answers "medium not present" */
    *bsize = shared ? (uint16_t)card.csd.sector_size : 0;
}

bool tud_msc_start_stop_cb(uint8_t lun, uint8_t power_condition, bool start, bool load_eject)
{
    (void)lun; (void)power_condition; (void)start; (void)load_eject;
    return true;   /* an eject on the host changes nothing here: SD_MODE gives the card back */
}

static int32_t io(uint8_t lun, uint32_t lba, uint32_t offset, void *buf, uint32_t n, int write)
{
    uint32_t ss = card.csd.sector_size;
    if (!shared || !ss || offset % ss || n % ss || !ioq) { tud_msc_set_sense(lun, SCSI_SENSE_NOT_READY, 0x3A, 0x00); return -1; }
    io_t r = { .write = (uint8_t)write, .lba = lba + offset / ss, .count = n / ss, .buf = buf };
    /* TinyUSB has one I/O outstanding, and its done hands the slot back first: the queue has room */
    if (xQueueSend(ioq, &r, pdMS_TO_TICKS(100)) != pdTRUE) { tud_msc_set_sense(lun, SCSI_SENSE_NOT_READY, 0x04, 0x01); return -1; }
    return TUD_MSC_RET_ASYNC;
}

int32_t tud_msc_read10_cb(uint8_t lun, uint32_t lba, uint32_t offset, void *buf, uint32_t n) { return io(lun, lba, offset, buf, n, 0); }
int32_t tud_msc_write10_cb(uint8_t lun, uint32_t lba, uint32_t offset, uint8_t *buf, uint32_t n) { return io(lun, lba, offset, buf, n, 1); }

int32_t tud_msc_scsi_cb(uint8_t lun, uint8_t const cmd[16], void *buf, uint16_t n)
{
    (void)buf; (void)n;
    if (cmd[0] == SCSI_CMD_PREVENT_ALLOW_MEDIUM_REMOVAL) return 0;
    tud_msc_set_sense(lun, SCSI_SENSE_ILLEGAL_REQUEST, 0x20, 0x00);   /* invalid command operation code */
    return -1;
}
