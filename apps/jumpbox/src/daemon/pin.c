#include "pin.h"

#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define ROUNDS 10000
#define FREE_TRIES 5
#define FIRST_DELAY 60
#define MAX_DELAY 3600

/* ---- SHA-256 (FIPS 180-4) ---- */
static const uint32_t K[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98,
    0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
    0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8,
    0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
    0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819,
    0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,
    0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
    0xc67178f2};
#define ROR(x, n) ((x) >> (n) | (x) << (32 - (n)))

static void block(uint32_t h[8], const unsigned char *p)
{
    uint32_t w[64], v[8];
    for (int i = 0; i < 16; i++) w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = ROR(w[i - 15], 7) ^ ROR(w[i - 15], 18) ^ w[i - 15] >> 3;
        uint32_t s1 = ROR(w[i - 2], 17) ^ ROR(w[i - 2], 19) ^ w[i - 2] >> 10;
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    memcpy(v, h, sizeof v);
    for (int i = 0; i < 64; i++) {
        uint32_t t1 = v[7] + (ROR(v[4], 6) ^ ROR(v[4], 11) ^ ROR(v[4], 25)) + ((v[4] & v[5]) ^ (~v[4] & v[6])) + K[i] + w[i];
        uint32_t t2 = (ROR(v[0], 2) ^ ROR(v[0], 13) ^ ROR(v[0], 22)) + ((v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]));
        memmove(v + 1, v, 7 * sizeof *v);
        v[4] += t1;
        v[0] = t1 + t2;
    }
    for (int i = 0; i < 8; i++) h[i] += v[i];
}

void sha256(const void *data, size_t len, unsigned char out[32])
{
    uint32_t h[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    const unsigned char *p = data;
    unsigned char t[128] = {0};
    size_t i = 0;
    for (; i + 64 <= len; i += 64) block(h, p + i);
    size_t r = len - i, tl = r < 56 ? 64 : 128;
    memcpy(t, p + i, r);
    t[r] = 0x80;
    for (int k = 0; k < 8; k++) t[tl - 1 - k] = (unsigned char)((uint64_t)len * 8 >> (8 * k));
    block(h, t);
    if (tl == 128) block(h, t + 64);
    for (int k = 0; k < 32; k++) out[k] = (unsigned char)(h[k / 4] >> (24 - 8 * (k % 4)));
}

static void hex(const unsigned char *b, size_t n, char *out)
{
    for (size_t i = 0; i < n; i++) snprintf(out + 2 * i, 3, "%02x", b[i]);
}

void pin_hash(const char *salt, const char *pin, char out[65])
{
    unsigned char d[32], buf[32 + 64 + 16];
    size_t sl = strlen(salt), pl = strlen(pin);
    memcpy(buf, salt, sl);
    memcpy(buf + sl, pin, pl);
    sha256(buf, sl + pl, d);
    for (int i = 1; i < ROUNDS; i++) {   /* d + salt + pin each round */
        memcpy(buf, d, 32);
        memcpy(buf + 32, salt, sl);
        memcpy(buf + 32 + sl, pin, pl);
        sha256(buf, 32 + sl + pl, d);
    }
    hex(d, 32, out);
}

/* ---- the file: "<idle> <salt> <hash>\n", or "<idle> - -" with no PIN ---- */

static int save(pin_t *p)
{
    char tmp[sizeof p->path + 4], line[128];
    snprintf(tmp, sizeof tmp, "%s.new", p->path);
    int l = snprintf(line, sizeof line, "%d %s %s\n", p->idle_min, p->hash[0] ? p->salt : "-", p->hash[0] ? p->hash : "-");
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
    if (fd < 0) return -1;
    int bad = write(fd, line, (size_t)l) != l;
    bad |= fsync(fd) != 0;
    bad |= close(fd) != 0;
    if (bad || rename(tmp, p->path)) {
        unlink(tmp);
        return -1;
    }
    return 0;
}

void pin_open(pin_t *p, const char *var_dir)
{
    memset(p, 0, sizeof *p);
    p->idle_min = 5;
    p->delay = FIRST_DELAY;
    snprintf(p->path, sizeof p->path, "%s/pin", var_dir);
    FILE *f = fopen(p->path, "r");
    if (!f) return;
    int idle;
    char salt[40], hash[80];
    if (fscanf(f, "%d %39s %79s", &idle, salt, hash) == 3 && idle >= 1 && idle <= 60) {
        p->idle_min = idle;
        if (strlen(salt) == 32 && strlen(hash) == 64) {
            memcpy(p->salt, salt, 33);
            memcpy(p->hash, hash, 65);
        }
    }
    fclose(f);
}

static int valid_pin(const char *s)
{
    size_t l = strlen(s);
    return l >= 4 && l <= 8 && strspn(s, "0123456789") == l;
}

static int reply(char *r, size_t n, int ok, const char *fmt, const char *arg)
{
    char m[160];
    snprintf(m, sizeof m, fmt, arg);
    snprintf(r, n, "%s%s%s", ok ? "OK" : "ERR", m[0] ? " " : "", m);
    return ok ? 0 : -1;
}

/* a try at the current PIN: 0 right, else -1 with the reply written (wrong, or still waiting) */
static int try_pin(pin_t *p, const char *pin, long long now, char *r, size_t n)
{
    char h[65], m[48];
    if (now < p->wait_until) {
        snprintf(m, sizeof m, "%lld", p->wait_until - now);
        return reply(r, n, 0, "wait %s s", m);
    }
    pin_hash(p->salt, valid_pin(pin) ? pin : "x", h);
    unsigned char diff = 0;   /* constant time */
    for (int i = 0; i < 64; i++) diff |= (unsigned char)(h[i] ^ p->hash[i]);
    if (!diff && valid_pin(pin)) {
        if (p->fails) fprintf(stderr, "jumpboxd: screen PIN right after %d wrong tries\n", p->fails);
        p->fails = 0;
        p->delay = FIRST_DELAY;
        return 0;
    }
    p->fails++;
    if (p->fails >= FREE_TRIES) {
        p->wait_until = now + p->delay;
        fprintf(stderr, "jumpboxd: screen PIN wrong %d times: no tries for %d s\n", p->fails, p->delay);
        snprintf(m, sizeof m, "%d", p->delay);
        p->delay = p->delay * 2 > MAX_DELAY ? MAX_DELAY : p->delay * 2;
        return reply(r, n, 0, "wrong PIN: wait %s s", m);
    }
    fprintf(stderr, "jumpboxd: screen PIN wrong (%d)\n", p->fails);
    snprintf(m, sizeof m, "%d", FREE_TRIES - p->fails);
    return reply(r, n, 0, "wrong PIN (%s tries before a delay)", m);
}

static int set_new(pin_t *p, const char *pin, char *r, size_t n)
{
    pin_t old = *p;
    unsigned char rnd[16];
    int fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
    if (fd < 0 || read(fd, rnd, sizeof rnd) != (ssize_t)sizeof rnd) {
        if (fd >= 0) close(fd);
        return reply(r, n, 0, "no random salt%s", "");
    }
    close(fd);
    hex(rnd, sizeof rnd, p->salt);
    pin_hash(p->salt, pin, p->hash);
    if (save(p)) {
        *p = old;
        return reply(r, n, 0, "cannot save the PIN%s", "");
    }
    fprintf(stderr, "jumpboxd: screen PIN %s\n", old.hash[0] ? "changed" : "set");
    return reply(r, n, 1, "", "");
}

int pin_command(pin_t *p, const char *args, int admin, long long now, char *r, size_t n)
{
    char verb[8] = "", a1[16] = "", a2[16] = "", extra[2] = "";
    int k = sscanf(args, " %7s %15s %15s %1s", verb, a1, a2, extra);
    int set = p->hash[0] != 0;
    if (k < 1 || k > 3) return reply(r, n, 0, "expected pin status|check|set|clear|idle%s", "");
    if (!strcmp(verb, "status") && k == 1) {
        char m[64];
        snprintf(m, sizeof m, "set=%d idle=%d wait=%lld", set, p->idle_min, now < p->wait_until ? p->wait_until - now : 0);
        return reply(r, n, 1, "%s", m);
    }
    if (!strcmp(verb, "check") && k == 2) {
        if (!set) return reply(r, n, 1, "", "");
        return try_pin(p, a1, now, r, n) ? -1 : reply(r, n, 1, "", "");
    }
    if (!strcmp(verb, "set") && (k == 2 || k == 3)) {
        const char *nw = k == 3 ? a2 : a1;
        if (!valid_pin(nw)) return reply(r, n, 0, "PIN: 4 to 8 digits%s", "");
        if (k == 2 && set && !admin) return reply(r, n, 0, "the current PIN first: pin set <old> <new>%s", "");
        if (k == 3 && set && try_pin(p, a1, now, r, n)) return -1;
        return set_new(p, nw, r, n);
    }
    if (!strcmp(verb, "clear") && k <= 2) {
        if (!set) return reply(r, n, 1, "", "");
        if (k == 1 && !admin) return reply(r, n, 0, "the current PIN first: pin clear <old>%s", "");
        if (k == 2 && try_pin(p, a1, now, r, n)) return -1;
        pin_t old = *p;
        p->hash[0] = p->salt[0] = 0;
        if (save(p)) {
            *p = old;
            return reply(r, n, 0, "cannot save%s", "");
        }
        p->fails = 0;
        p->wait_until = 0;
        p->delay = FIRST_DELAY;
        fprintf(stderr, "jumpboxd: screen PIN removed%s\n", k == 1 ? " (reset from the web)" : "");
        return reply(r, n, 1, "", "");
    }
    if (!strcmp(verb, "idle") && k == 2) {
        char *end;
        long m = strtol(a1, &end, 10);
        if (!admin) return reply(r, n, 0, "from the web only%s", "");
        if (*end || m < 1 || m > 60) return reply(r, n, 0, "idle: 1 to 60 minutes%s", "");
        int was = p->idle_min;
        p->idle_min = (int)m;
        if (save(p)) {
            p->idle_min = was;
            return reply(r, n, 0, "cannot save%s", "");
        }
        return reply(r, n, 1, "", "");
    }
    return reply(r, n, 0, "expected pin status|check|set|clear|idle%s", "");
}
