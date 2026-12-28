/* CM0 V4L2 image encoder. One persistent, synchronous RGB565 -> JPEG session.
 * gcc -shared -fPIC -O3 -Wall -Wextra -o p4jpeg.so p4jpeg.c */
#include <errno.h>
#include <fcntl.h>
#include <linux/videodev2.h>
#include <poll.h>
#include <stdint.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#define IN V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE
#define OUT V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE
static int fd = -1;
struct slot { void *mem; unsigned size; };
static struct slot in, out;
static unsigned bytes, width, height;
static uint16_t columns[800];

static int call(unsigned long request, void *p)
{
    int rc;
    do rc = ioctl(fd, request, p); while (rc < 0 && errno == EINTR);
    return rc;
}

void jpeg_close(void)
{
    int saved = errno;
    if (fd >= 0) close(fd);
    fd = -1;
    if (in.mem && in.mem != MAP_FAILED) munmap(in.mem, in.size);
    if (out.mem && out.mem != MAP_FAILED) munmap(out.mem, out.size);
    in.mem = out.mem = NULL;
    errno = saved;
}

static int format(unsigned type, unsigned fmt, unsigned w, unsigned h)
{
    struct v4l2_format f = { .type = type };
    struct v4l2_pix_format_mplane *p = &f.fmt.pix_mp;
    p->width = w; p->height = h; p->pixelformat = fmt;
    p->field = V4L2_FIELD_NONE;
    if (call(VIDIOC_S_FMT, &f)) return -1;
    if (p->width != w || p->height != h || p->pixelformat != fmt ||
        p->num_planes != 1 || (type == IN && p->plane_fmt[0].bytesperline != w*2)) {
        errno = EINVAL; return -1;
    }
    return 0;
}

static int allocate(unsigned type, struct slot *s)
{
    struct v4l2_requestbuffers req = { .count=1, .memory=V4L2_MEMORY_MMAP, .type=type };
    struct v4l2_plane plane = {0};
    struct v4l2_buffer b = { .type=type, .memory=V4L2_MEMORY_MMAP, .length=1, .m.planes=&plane };
    if (call(VIDIOC_REQBUFS, &req) || call(VIDIOC_QUERYBUF, &b)) return -1;
    s->size = plane.length;
    s->mem = mmap(NULL, s->size, PROT_READ|PROT_WRITE, MAP_SHARED, fd, plane.m.mem_offset);
    return s->mem == MAP_FAILED ? -1 : 0;
}

int jpeg_open(const char *path, unsigned w, unsigned h, int quality)
{
    jpeg_close();
    if (!w || !h || w > 800 || h > 480) { errno=EINVAL; return -1; }
    fd = open(path, O_RDWR|O_NONBLOCK|O_CLOEXEC);
    if (fd < 0) return -1;
    struct v4l2_control ctrl = { .id=V4L2_CID_JPEG_COMPRESSION_QUALITY, .value=quality };
    unsigned a=IN, b=OUT;
    bytes = w*h*2;
    width = w;
    height = h;
    for (unsigned x = 0; x < w; ++x) columns[x] = (2*x+1)*800/(2*w);
    if (format(IN, V4L2_PIX_FMT_RGB565, w, h) || format(OUT, V4L2_PIX_FMT_JPEG, w, h) ||
        call(VIDIOC_S_CTRL, &ctrl) || allocate(IN, &in) || allocate(OUT, &out) ||
        in.size < bytes || call(VIDIOC_STREAMON, &a) || call(VIDIOC_STREAMON, &b)) {
        jpeg_close(); return -1;
    }
    return 0;
}

int jpeg_encode(const void *raw, unsigned len, void *dst, unsigned cap)
{
    if (fd < 0 || !raw || !dst) { errno=EINVAL; return -1; }
    if (len == bytes) {
        memcpy(in.mem, raw, bytes);
    } else if (len == 800*480*2) {
        /* Centre-sampled RGB565 reduction straight into the mapped encoder input. */
        uint16_t *outrow = in.mem;
        for (unsigned y = 0; y < height; ++y) {
            unsigned sy = (2*y+1)*480/(2*height);
            const uint16_t *row = (const uint16_t *)raw + sy*800;
            for (unsigned x = 0; x < width; ++x) *outrow++ = row[columns[x]];
        }
    } else { errno=EINVAL; return -1; }
    struct v4l2_plane ip = { .bytesused=bytes, .length=in.size }, op = { .length=out.size };
    struct v4l2_buffer i = { .type=IN, .memory=V4L2_MEMORY_MMAP, .length=1, .m.planes=&ip };
    struct v4l2_buffer o = { .type=OUT, .memory=V4L2_MEMORY_MMAP, .length=1, .m.planes=&op };
    if (call(VIDIOC_QBUF,&o) || call(VIDIOC_QBUF,&i)) return -1;
    struct pollfd p = { .fd=fd, .events=POLLIN };
    int rc = poll(&p, 1, 1500);
    if (rc <= 0) { if (!rc) errno=ETIMEDOUT; return -1; }
    if (call(VIDIOC_DQBUF,&o) || call(VIDIOC_DQBUF,&i)) return -1;
    if ((o.flags & V4L2_BUF_FLAG_ERROR) || op.data_offset >= op.bytesused ||
        op.bytesused > out.size || op.bytesused - op.data_offset > cap) {
        errno=EIO; return -1;
    }
    unsigned n = op.bytesused - op.data_offset;
    memcpy(dst, (uint8_t *)out.mem + op.data_offset, n);
    return (int)n;
}
