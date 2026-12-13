#include "camera.h"
#include "display.h"
#include "link.h"
#include <fcntl.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_video_device.h"
#include "esp_video_init.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "linux/videodev2.h"

static const char *TAG = "camera";
#define CAM_BUFS 3

static int present, running, previewing, stop_req;
static int cam_fd = -1, enc_fd = -1;
static uint8_t *cam_buf[CAM_BUFS], *enc_buf;
static size_t cam_len[CAM_BUFS], enc_len;
static TaskHandle_t task;
static czl_video_info cur;
static char sensor_name[17] = "unknown";

int camera_present(void) { return present; }
int camera_previewing(void) { return running && previewing; }

static int set_ctrl(int fd, uint32_t id, int32_t v)
{
    struct v4l2_ext_control c = { .id = id, .value = v };
    struct v4l2_ext_controls cs = { .ctrl_class = V4L2_CID_CODEC_CLASS, .count = 1, .controls = &c };
    return ioctl(fd, VIDIOC_S_EXT_CTRLS, &cs);
}

esp_err_t camera_init(i2c_master_bus_handle_t i2c)
{
    static const esp_video_init_csi_config_t csi = {
        .sccb_config = { .init_sccb = false, .i2c_handle = NULL, .freq = 100000 },
        .reset_pin = -1, .pwdn_pin = -1,   /* (?) not in our pinout notes: check the CSI connector */
        .dont_init_ldo = true,              /* display.c already holds the MIPI PHY LDO (chan 3, 2.5 V) */
    };
    esp_video_init_csi_config_t c = csi;
    c.sccb_config.i2c_handle = i2c;
    esp_video_init_config_t cfg = { .csi = &c };
    if (esp_video_init(&cfg) != ESP_OK) { ESP_LOGW(TAG, "no camera sensor found"); return ESP_OK; }
    int fd = open(ESP_VIDEO_MIPI_CSI_DEVICE_NAME, O_RDONLY);
    if (fd < 0) { ESP_LOGW(TAG, "no camera on MIPI-CSI"); return ESP_OK; }
    struct v4l2_capability cap;
    if (ioctl(fd, VIDIOC_QUERYCAP, &cap) == 0) {
        size_t n = strnlen((const char *)cap.card, sizeof cap.card);
        if (n > sizeof sensor_name - 1) n = sizeof sensor_name - 1;
        memcpy(sensor_name, cap.card, n); sensor_name[n] = 0;
    }
    close(fd);
    present = 1;
    ESP_LOGI(TAG, "camera found: %s", sensor_name);
    return ESP_OK;
}

static void close_all(void)
{
    int t = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    if (cam_fd >= 0) { ioctl(cam_fd, VIDIOC_STREAMOFF, &t); close(cam_fd); cam_fd = -1; }
    if (enc_fd >= 0) {
        ioctl(enc_fd, VIDIOC_STREAMOFF, &t);
        t = V4L2_BUF_TYPE_VIDEO_OUTPUT; ioctl(enc_fd, VIDIOC_STREAMOFF, &t);
        close(enc_fd); enc_fd = -1;
    }
}

static int open_pipeline(const czl_video_start *req)
{
    cam_fd = open(ESP_VIDEO_MIPI_CSI_DEVICE_NAME, O_RDONLY);
    if (cam_fd < 0) return CZL_VID_NO_CAMERA;
    /* Quick path: the sensor runs its Kconfig default mode (SC2336 720p60, OV5647 800x640@50).
     * TODO: pick the closest mode to req via VIDIOC_ENUM_FRAMESIZES / sensor format ioctl. */
    struct v4l2_format f = { .type = V4L2_BUF_TYPE_VIDEO_CAPTURE };
    if (ioctl(cam_fd, VIDIOC_G_FMT, &f)) return CZL_VID_ERROR;
    int w = (int)f.fmt.pix.width, h = (int)f.fmt.pix.height;
    f.fmt.pix.pixelformat = V4L2_PIX_FMT_YUV420;   /* what the H.264 encoder and the PPA both take */
    if (ioctl(cam_fd, VIDIOC_S_FMT, &f)) return CZL_VID_BAD_MODE;
    struct v4l2_streamparm sp = { .type = V4L2_BUF_TYPE_VIDEO_CAPTURE };
    int fps = req->fps;
    if (ioctl(cam_fd, VIDIOC_G_PARM, &sp) == 0 && sp.parm.capture.timeperframe.numerator)
        fps = (int)(sp.parm.capture.timeperframe.denominator / sp.parm.capture.timeperframe.numerator);
    cur = (czl_video_info){ CZL_VID_OK, (uint16_t)w, (uint16_t)h, (uint8_t)fps, "" };
    memcpy(cur.sensor, sensor_name, sizeof cur.sensor);

    struct v4l2_requestbuffers rb = { .count = CAM_BUFS, .type = V4L2_BUF_TYPE_VIDEO_CAPTURE, .memory = V4L2_MEMORY_MMAP };
    if (ioctl(cam_fd, VIDIOC_REQBUFS, &rb)) return CZL_VID_ERROR;
    for (int i = 0; i < CAM_BUFS; i++) {
        struct v4l2_buffer b = { .index = (uint32_t)i, .type = V4L2_BUF_TYPE_VIDEO_CAPTURE, .memory = V4L2_MEMORY_MMAP };
        if (ioctl(cam_fd, VIDIOC_QUERYBUF, &b)) return CZL_VID_ERROR;
        cam_buf[i] = mmap(NULL, b.length, PROT_READ | PROT_WRITE, MAP_SHARED, cam_fd, b.m.offset);
        cam_len[i] = b.length;
        if (ioctl(cam_fd, VIDIOC_QBUF, &b)) return CZL_VID_ERROR;
    }

    if (req->flags & CZL_VID_STREAM) {
        enc_fd = open(ESP_VIDEO_H264_DEVICE_NAME, O_RDWR);
        if (enc_fd < 0) return CZL_VID_ERROR;
        set_ctrl(enc_fd, V4L2_CID_MPEG_VIDEO_H264_I_PERIOD, req->gop ? req->gop : fps);
        set_ctrl(enc_fd, V4L2_CID_MPEG_VIDEO_BITRATE, (int32_t)(req->kbps ? req->kbps : 6000) * 1000);
        set_ctrl(enc_fd, V4L2_CID_MPEG_VIDEO_H264_MIN_QP, 22);
        set_ctrl(enc_fd, V4L2_CID_MPEG_VIDEO_H264_MAX_QP, 40);
        struct v4l2_format in = { .type = V4L2_BUF_TYPE_VIDEO_OUTPUT };
        in.fmt.pix.width = w; in.fmt.pix.height = h; in.fmt.pix.pixelformat = V4L2_PIX_FMT_YUV420;
        struct v4l2_format out = { .type = V4L2_BUF_TYPE_VIDEO_CAPTURE };
        out.fmt.pix.width = w; out.fmt.pix.height = h; out.fmt.pix.pixelformat = V4L2_PIX_FMT_H264;
        struct v4l2_requestbuffers ri = { .count = 1, .type = V4L2_BUF_TYPE_VIDEO_OUTPUT, .memory = V4L2_MEMORY_USERPTR };
        struct v4l2_requestbuffers ro = { .count = 1, .type = V4L2_BUF_TYPE_VIDEO_CAPTURE, .memory = V4L2_MEMORY_MMAP };
        if (ioctl(enc_fd, VIDIOC_S_FMT, &in) || ioctl(enc_fd, VIDIOC_REQBUFS, &ri) ||
            ioctl(enc_fd, VIDIOC_S_FMT, &out) || ioctl(enc_fd, VIDIOC_REQBUFS, &ro)) return CZL_VID_BAD_MODE;
        struct v4l2_buffer b = { .index = 0, .type = V4L2_BUF_TYPE_VIDEO_CAPTURE, .memory = V4L2_MEMORY_MMAP };
        if (ioctl(enc_fd, VIDIOC_QUERYBUF, &b)) return CZL_VID_ERROR;
        enc_buf = mmap(NULL, b.length, PROT_READ | PROT_WRITE, MAP_SHARED, enc_fd, b.m.offset);
        enc_len = b.length;
        if (ioctl(enc_fd, VIDIOC_QBUF, &b)) return CZL_VID_ERROR;
        int t = V4L2_BUF_TYPE_VIDEO_CAPTURE; if (ioctl(enc_fd, VIDIOC_STREAMON, &t)) return CZL_VID_ERROR;
        t = V4L2_BUF_TYPE_VIDEO_OUTPUT;     if (ioctl(enc_fd, VIDIOC_STREAMON, &t)) return CZL_VID_ERROR;
    }
    int t = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    if (ioctl(cam_fd, VIDIOC_STREAMON, &t)) return CZL_VID_ERROR;
    return CZL_VID_OK;
}

/* one encoded access unit -> host (dropped, not queued, if the link is busy: video stays live) */
static void ship(const uint8_t *au, size_t n, uint32_t frame, int key)
{
    static int need_key;
    if (need_key && !key) return;   /* after a drop, resume at the next keyframe so the stream stays decodable */
    czl_video_hdr vh = { frame, (uint64_t)esp_timer_get_time(), (uint8_t)key };
    uint8_t h[16]; czl_video_hdr_enc(h, &vh);
    need_key = link_send_big(CZL_VIDEO_DATA, h, sizeof h, au, n) != 0;
}

static void cam_task(void *arg)
{
    (void)arg;
    uint32_t frame = 0; int64_t t0 = esp_timer_get_time(); uint32_t win = 0;
    while (!stop_req) {
        struct v4l2_buffer cb = { .type = V4L2_BUF_TYPE_VIDEO_CAPTURE, .memory = V4L2_MEMORY_MMAP };
        if (ioctl(cam_fd, VIDIOC_DQBUF, &cb)) { vTaskDelay(1); continue; }
        if (enc_fd >= 0) {   /* zero copy: the encoder reads the camera buffer in place */
            struct v4l2_buffer ib = { .index = 0, .type = V4L2_BUF_TYPE_VIDEO_OUTPUT, .memory = V4L2_MEMORY_USERPTR,
                                      .m.userptr = (unsigned long)cam_buf[cb.index], .length = cam_len[cb.index] };
            struct v4l2_buffer ob = { .type = V4L2_BUF_TYPE_VIDEO_CAPTURE, .memory = V4L2_MEMORY_MMAP };
            if (ioctl(enc_fd, VIDIOC_QBUF, &ib) == 0 && ioctl(enc_fd, VIDIOC_DQBUF, &ob) == 0) {
                if (ob.bytesused) ship(enc_buf, ob.bytesused, frame, (ob.flags & V4L2_BUF_FLAG_KEYFRAME) || czl_h264_is_key(enc_buf, ob.bytesused));
                ioctl(enc_fd, VIDIOC_QBUF, &ob);
                ioctl(enc_fd, VIDIOC_DQBUF, &ib);
            }
        }
        if (previewing) display_preview_yuv420(cam_buf[cb.index], cur.width, cur.height);
        ioctl(cam_fd, VIDIOC_QBUF, &cb);
        frame++; win++;
        int64_t now = esp_timer_get_time();
        if (now - t0 > 5000000) { ESP_LOGI(TAG, "%.1f fps", win * 1e6 / (now - t0)); t0 = now; win = 0; }
    }
    close_all();
    running = 0; task = NULL;
    vTaskDelete(NULL);
}

void camera_stop(void)
{
    if (!running) return;
    stop_req = 1;
    while (running) vTaskDelay(pdMS_TO_TICKS(5));
    previewing = 0;
    ESP_LOGI(TAG, "stopped");
}

void camera_start(const czl_video_start *req, czl_video_info *info)
{
    camera_stop();
    memset(info, 0, sizeof *info);
    if (!present) { info->status = CZL_VID_NO_CAMERA; strcpy(info->sensor, "none"); return; }
    int st = open_pipeline(req);
    if (st != CZL_VID_OK) { close_all(); info->status = (uint8_t)st; memcpy(info->sensor, sensor_name, sizeof info->sensor); return; }
    *info = cur;
    previewing = (req->flags & CZL_VID_PREVIEW) != 0;
    stop_req = 0; running = 1;
    xTaskCreatePinnedToCore(cam_task, "camera", 6144, NULL, 7, &task, 1);   /* core 1: away from USB/Wi-Fi rx */
    ESP_LOGI(TAG, "streaming %s %dx%d @ %d fps%s", sensor_name, cur.width, cur.height, cur.fps, previewing ? " + preview" : "");
}
