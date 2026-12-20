/*
 * core_engine.c -- Shared freestanding C scene-IR interpreter + compositor core
 * for @remotion-rattle/player.
 *
 * This exact source file is compiled twice:
 *   1. clang --target=wasm32-unknown-unknown ... -> build/engine.wasm  (browser engine)
 *   2. gcc -O3 -shared -fPIC                  -> build/libcore_native.so (host cross-check)
 *
 * Why compile C ourselves instead of using Rattle directly?
 *   Rattle's compiler only supports x86-64 Linux (see
 *   /home/antigravity/rattle/rattle/README.md line 25:
 *   "Rattle only supports x86-64 Linux."). It has no wasm32 backend today, and
 *   build/remotion-rattle is an ELF 64-bit x86-64 binary. The browser engine
 *   therefore compiles the same pure-C Scene IR interpreter / compositor core
 *   that we also compile natively for x86-64, and we prove bit-exact equality
 *   between native x86-64 and WASM32 outputs on identical Scene IR packets.
 *
 * Design constraints:
 *   - ZERO libc / zero WASM imports (WebAssembly.instantiate(bytes, {})).
 *   - ZERO floating point in any pixel/compositing/animation math. Only
 *     int32/uint32/int64/uint64 integer arithmetic, so x86-64 and wasm32
 *     produce bit-identical RGBA bytes.
 *   - All positions/sizes/radii are Q16.16 fixed point (int32).
 *   - Memory is a single static BSS arena (no malloc; .wasm file stays tiny
 *     because .bss is not stored in the binary, pages are zero-initialized).
 *
 * Arena layout (80 MiB total, all offsets relative to ARENA):
 *   [0 MiB  ..  4 MiB)  SCENE   scene IR packet buffer (header + 64B ops)
 *   [4 MiB  .. 44 MiB)  TEX     texture pool (up to 8 RGBA32 slots, bump alloc)
 *   [44 MiB .. 80 MiB)  FB      RGBA32 framebuffer (up to 3840x2160x4 = 33.2MB)
 *
 * Scene IR binary packet (little-endian int32 words):
 *   Header (8 words / 32 bytes):
 *     [0] width   [1] height  [2] fps_num [3] fps_den
 *     [4] durationInFrames    [5] n_ops   [6] flags   [7] reserved
 *   Op record (16 words / 64 bytes), repeated n_ops times:
 *     [0]  kind      (1..7)
 *     [1]  from_q16  (global start frame, Q16.16; may be NEGATIVE)
 *     [2]  dur_q16   (duration in frames, Q16.16; <=0 means inactive)
 *     [3]  ease      (0 linear, 1 inQuad, 2 outQuad, 3 outCubic, 4 smoothstep,
 *                     5 inOutCubic, 6 inCubic, 7 sineInOut, 8 step)
 *     [4..15] kind-specific payload
 *
 *   An op is active iff frame_q16 >= from_q16 && frame_q16 < from_q16+dur_q16.
 *   Local normalized progress t_q16 = (frame_q16 - from_q16)<<16 / dur_q16,
 *   clamped to [0,65536], then passed through the integer easing curve.
 *
 * Op kinds:
 *   1 BG_SOLID:
 *     [4] r [5] g [6] b [7] a   (a 0..255) -> direct write (replaces fb pixels)
 *   2 BG_GRADIENT:
 *     [4] r0 [5] g0 [6] b0 [7] r1 [8] g1 [9] b1
 *     [10] dir (0 vertical top->bottom, 1 horizontal left->right, 2 diagonal)
 *     [11] a (0..255; 255 = direct write; else blended)
 *   3 RECT:
 *     [4] x0_q16 [5] y0_q16 [6] x1_q16 [7] y1_q16   (animated top-left)
 *     [8] w_px [9] h_px  [10] r [11] g [12] b [13] a
 *     [14] blend (0 normal, 1 multiply, 2 screen, 3 add, 4 difference)
 *     [15] reserved
 *   4 CIRCLE:
 *     [4] cx0_q16 [5] cy0_q16 [6] cx1_q16 [7] cy1_q16
 *     [8] r0_q16 [9] r1_q16
 *     [10] r [11] g [12] b [13] a  [14] blend  [15] reserved
 *   5 STAR:
 *     [4] cx_q16 [5] cy_q16 [6] outer_r_q16 [7] inner_r_q16
 *     [8] points (5..32) [9] rot_q16 (radians Q16)
 *     [10] r [11] g [12] b [13] a  [14] blend  [15] reserved
 *   6 LINE:
 *     [4] x0_q16 [5] y0_q16 [6] x1_q16 [7] y1_q16
 *     [8] width_q16 [9] r [10] g [11] b [12] a [13] blend [14] cap=0 [15] res
 *   7 IMAGE:
 *     [4] tex_id [5] x_q16 [6] y_q16 [7] w_q16 [8] h_q16
 *     [9] alpha (0..255) [10] blend
 *     [11] flags (bit0 nearest, bit1 tint)
 *     [12] tint_r [13] tint_g [14] tint_b [15] reserved
 *
 * Exported API (wasm32 i32 / native long for pointers):
 *   long arena_ptr(void), int arena_size(void)
 *   long scene_ptr(void), int scene_max_bytes(void)
 *   long tex_region_ptr(void), int tex_region_size(void)
 *   long fb_ptr(void), int fb_max_bytes(void)
 *   int  layout_info(int which)
 *   int  version(void)
 *   void tex_reset(void)
 *   long tex_alloc(int id, int w, int h)
 *   long render_frame(long scene_ptr, int frame_q16, int out_w, int out_h)
 *   int  stts_total_delta(const int *entries, int n_entries)
 *   int  rational_fps_q16(int timescale, int sample_delta)
 */

typedef signed char i8;
typedef unsigned char u8;
typedef short i16;
typedef unsigned short u16;
typedef int i32;
typedef unsigned int u32;
typedef long long i64;
typedef unsigned long long u64;
typedef unsigned long ulong;

#if defined(__wasm__)
#define WASM_EXPORT(name) __attribute__((export_name(#name))) __attribute__((used)) __attribute__((visibility("default")))
#else
#define WASM_EXPORT(name) __attribute__((used)) __attribute__((visibility("default")))
#endif

#define ARENA_BYTES (80u * 1024u * 1024u)
#define SCENE_OFF 0u
#define SCENE_MAX (4u * 1024u * 1024u)
#define TEX_OFF (4u * 1024u * 1024u)
#define TEX_MAX (40u * 1024u * 1024u)
#define FB_OFF (44u * 1024u * 1024u)
#define FB_MAX (36u * 1024u * 1024u)
#define MAX_TEX_SLOTS 8
#define MAX_DIM 8192

#define CORE_VERSION 0x00010001

/* Static BSS arena: zero-filled, not stored in the .wasm binary. */
static u8 ARENA[ARENA_BYTES];

/* Texture slot table */
static long TEX_PTR[MAX_TEX_SLOTS];
static i32 TEX_W[MAX_TEX_SLOTS];
static i32 TEX_H[MAX_TEX_SLOTS];
static i32 TEX_USED[MAX_TEX_SLOTS];
static i32 TEX_BUMP;

/* Scratch tables (BSS) */
static u32 GRAD_LUT[16384];
static i32 ROW_COV[8192];
static i32 POLY_X[64];
static i32 POLY_Y[64];
static i32 POLY_XS[64];

/* ------------------------------------------------------------------ */
/* Freestanding libc stubs (no imports; also satisfy loop-idiom pass) */
/* ------------------------------------------------------------------ */
void *memcpy(void *dst, const void *src, ulong n) {
    u8 *d = (u8 *)dst;
    const u8 *s = (const u8 *)src;
    while (n--) *d++ = *s++;
    return dst;
}

void *memmove(void *dst, const void *src, ulong n) {
    u8 *d = (u8 *)dst;
    const u8 *s = (const u8 *)src;
    if (d < s) {
        while (n--) *d++ = *s++;
    } else if (d > s) {
        d += n;
        s += n;
        while (n--) *--d = *--s;
    }
    return dst;
}

void *memset(void *dst, int c, ulong n) {
    u8 *d = (u8 *)dst;
    u8 v = (u8)c;
    if (n >= 16u && (((ulong)d) & 3u) == 0u) {
        u32 w = (u32)v;
        w |= w << 8;
        w |= w << 16;
        while (n >= 4u) {
            *(u32 *)d = w;
            d += 4;
            n -= 4;
        }
    }
    while (n--) *d++ = v;
    return dst;
}

int memcmp(const void *a, const void *b, ulong n) {
    const u8 *x = (const u8 *)a;
    const u8 *y = (const u8 *)b;
    while (n--) {
        if (*x != *y) return (int)*x - (int)*y;
        x++;
        y++;
    }
    return 0;
}

/* ------------------------------------------------------------------ */
/* Layout exports                                                      */
/* ------------------------------------------------------------------ */
WASM_EXPORT(arena_ptr)
long arena_ptr(void) { return (long)(ulong)ARENA; }

WASM_EXPORT(arena_size)
i32 arena_size(void) { return (i32)ARENA_BYTES; }

WASM_EXPORT(scene_ptr)
long scene_ptr(void) { return (long)(ulong)ARENA + (long)SCENE_OFF; }

WASM_EXPORT(scene_max_bytes)
i32 scene_max_bytes(void) { return (i32)SCENE_MAX; }

WASM_EXPORT(tex_region_ptr)
long tex_region_ptr(void) { return (long)(ulong)ARENA + (long)TEX_OFF; }

WASM_EXPORT(tex_region_size)
i32 tex_region_size(void) { return (i32)TEX_MAX; }

WASM_EXPORT(fb_ptr)
long fb_ptr(void) { return (long)(ulong)ARENA + (long)FB_OFF; }

WASM_EXPORT(fb_max_bytes)
i32 fb_max_bytes(void) { return (i32)FB_MAX; }

WASM_EXPORT(layout_info)
i32 layout_info(i32 which) {
    switch (which) {
        case 0: return (i32)(long)(ulong)ARENA;
        case 1: return (i32)ARENA_BYTES;
        case 2: return (i32)(long)(ulong)ARENA + (i32)SCENE_OFF;
        case 3: return (i32)SCENE_MAX;
        case 4: return (i32)(long)(ulong)ARENA + (i32)TEX_OFF;
        case 5: return (i32)TEX_MAX;
        case 6: return (i32)(long)(ulong)ARENA + (i32)FB_OFF;
        case 7: return (i32)FB_MAX;
        default: return -1;
    }
}

WASM_EXPORT(version)
i32 version(void) { return (i32)CORE_VERSION; }

WASM_EXPORT(tex_reset)
void tex_reset(void) {
    i32 i;
    for (i = 0; i < MAX_TEX_SLOTS; i++) {
        TEX_PTR[i] = 0;
        TEX_W[i] = 0;
        TEX_H[i] = 0;
        TEX_USED[i] = 0;
    }
    TEX_BUMP = 0;
}

WASM_EXPORT(tex_alloc)
long tex_alloc(i32 id, i32 w, i32 h) {
    i64 bytes;
    long ptr;
    if (id < 0 || id >= MAX_TEX_SLOTS) return 0;
    if (w <= 0 || h <= 0 || w > 8192 || h > 8192) return 0;
    bytes = (i64)w * (i64)h * 4;
    if ((i64)TEX_BUMP + bytes > (i64)TEX_MAX) return 0;
    TEX_BUMP = (TEX_BUMP + 15) & ~15;
    if ((i64)TEX_BUMP + bytes > (i64)TEX_MAX) return 0;
    ptr = (long)(ulong)ARENA + (long)TEX_OFF + (long)TEX_BUMP;
    TEX_BUMP += (i32)bytes;
    TEX_PTR[id] = ptr;
    TEX_W[id] = w;
    TEX_H[id] = h;
    TEX_USED[id] = 1;
    return ptr;
}

/* ------------------------------------------------------------------ */
/* Integer helpers                                                     */
/* ------------------------------------------------------------------ */
static int abs_i32(int v) { return v < 0 ? -v : v; }

static u64 isqrt64(u64 v) {
    u64 res = 0;
    u64 bit = 1ull << 62;
    while (bit > v) bit >>= 2;
    while (bit) {
        if (v >= res + bit) {
            v -= res + bit;
            res = (res >> 1) + bit;
        } else {
            res >>= 1;
        }
        bit >>= 2;
    }
    return res;
}

/*
 * Integer CORDIC sin/cos in Q16.16 radians.
 * Internal precision Q24; pure shifts/adds -> bit-exact across x86-64/wasm32.
 */
static void cordic_sincos_q16(i32 angle_q16, i32 *out_sin, i32 *out_cos) {
    static const i32 ATAN_TAB[16] = {
        13176795, 7778716, 4110060, 2086331, 1047214, 524117, 262123, 131069,
        65536, 32768, 16384, 8192, 4096, 2048, 1024, 512
    };
    const i32 PI_Q24 = 52707179;
    const i32 HALF_PI_Q24 = 26353589;
    const i32 TWO_PI_Q24 = 105414357;
    i32 a = angle_q16 << 8; /* Q16 rad -> Q24 rad */
    i32 x, y, k;
    i32 neg_cos = 0;
    while (a > TWO_PI_Q24) a -= TWO_PI_Q24;
    while (a < -TWO_PI_Q24) a += TWO_PI_Q24;
    if (a > HALF_PI_Q24) {
        a = PI_Q24 - a;
        neg_cos = 1;
    } else if (a < -HALF_PI_Q24) {
        a = -PI_Q24 - a;
        neg_cos = 1;
    }
    x = 10188014; /* 0.6072529350088813 * 2^24 (CORDIC gain inverse) */
    y = 0;
    for (k = 0; k < 16; k++) {
        i32 nx;
        if (a >= 0) {
            nx = x - (y >> k);
            y = y + (x >> k);
            a -= ATAN_TAB[k];
        } else {
            nx = x + (y >> k);
            y = y - (x >> k);
            a += ATAN_TAB[k];
        }
        x = nx;
    }
    if (neg_cos) x = -x;
    y = (y + 128) >> 8;
    x = (x + 128) >> 8;
    if (out_sin) *out_sin = y;
    if (out_cos) *out_cos = x;
}

static i32 cordic_cos_q16(i32 angle_q16) {
    i32 s, c;
    cordic_sincos_q16(angle_q16, &s, &c);
    return c;
}

static i32 cordic_sin_q16(i32 angle_q16) {
    i32 s, c;
    cordic_sincos_q16(angle_q16, &s, &c);
    return s;
}

static i32 lerp_q16(i32 a, i32 b, i32 t) {
    i64 d = (i64)b - (i64)a;
    return (i32)((i64)a + ((d * (i64)t) >> 16));
}

static i32 clamp_q16(i32 v) {
    if (v < 0) return 0;
    if (v > 65536) return 65536;
    return v;
}

/* Integer easing curves evaluated at t in [0,65536], returning [0,65536]. */
static i32 ease_q16(i32 kind, i32 t) {
    i64 x = (i64)t;
    switch (kind) {
        case 0: /* linear */
            return t;
        case 1: /* ease-in quad */
            return (i32)((x * x) >> 16);
        case 2: { /* ease-out quad */
            i64 u = 65536 - x;
            return (i32)(65536 - ((u * u) >> 16));
        }
        case 3: { /* ease-out cubic */
            i64 u = 65536 - x;
            i64 u2 = (u * u) >> 16;
            return (i32)(65536 - ((u2 * u) >> 16));
        }
        case 4: { /* smoothstep: 3t^2 - 2t^3 */
            i64 t2 = (x * x) >> 16;
            i64 t3 = (t2 * x) >> 16;
            return (i32)(3 * t2 - 2 * t3);
        }
        case 5: { /* ease-in-out cubic */
            if (x < 32768) {
                i64 t2 = (x * x) >> 16;
                i64 t3 = (t2 * x) >> 16;
                return (i32)(4 * t3);
            } else {
                i64 u = 65536 - x;
                i64 u2 = (u * u) >> 16;
                i64 u3 = (u2 * u) >> 16;
                return (i32)(65536 - 2 * u3);
            }
        }
        case 6: { /* ease-in cubic */
            i64 t2 = (x * x) >> 16;
            i64 t3 = (t2 * x) >> 16;
            return (i32)t3;
        }
        case 7: { /* sine in-out: (1 - cos(pi*t)) / 2 */
            i32 ang = (i32)(((i64)t * 205887) / 65536);
            i32 c = cordic_cos_q16(ang);
            return (i32)((65536 - c) / 2);
        }
        case 8: /* step */
            return t >= 32768 ? 65536 : 0;
        default:
            return t;
    }
}

static u32 pack_rgba(u32 r, u32 g, u32 b, u32 a) {
    return (r & 255u) | ((g & 255u) << 8) | ((b & 255u) << 16) | ((a & 255u) << 24);
}

/* Exact floor(x/255) for 0 <= x <= 65535 (verified exhaustively). */
static u32 div255(u32 x) {
    return ((x + 1u) * 257u) >> 16;
}

/*
 * Reciprocal table for (a * 255): RECIP_OUTA[a] = floor(2^32 / (a*255)).
 * Replaces integer division in the straight-alpha compositor with one
 * 64-bit multiply; fully deterministic across x86-64 and wasm32.
 */
static const u32 RECIP_OUTA[256] = {
    0u, 16843009u, 8421504u, 5614336u, 4210752u, 3368601u, 2807168u, 2406144u,
    2105376u, 1871445u, 1684300u, 1531182u, 1403584u, 1295616u, 1203072u, 1122867u,
    1052688u, 990765u, 935722u, 886474u, 842150u, 802048u, 765591u, 732304u,
    701792u, 673720u, 647808u, 623815u, 601536u, 580793u, 561433u, 543322u,
    526344u, 510394u, 495382u, 481228u, 467861u, 455216u, 443237u, 431872u,
    421075u, 410805u, 401024u, 391697u, 382795u, 374289u, 366152u, 358361u,
    350896u, 343734u, 336860u, 330255u, 323904u, 317792u, 311907u, 306236u,
    300768u, 295491u, 290396u, 285474u, 280716u, 276114u, 271661u, 267349u,
    263172u, 259123u, 255197u, 251388u, 247691u, 244101u, 240614u, 237225u,
    233930u, 230726u, 227608u, 224573u, 221618u, 218740u, 215936u, 213202u,
    210537u, 207938u, 205402u, 202927u, 200512u, 198153u, 195848u, 193597u,
    191397u, 189247u, 187144u, 185088u, 183076u, 181107u, 179180u, 177294u,
    175448u, 173639u, 171867u, 170131u, 168430u, 166762u, 165127u, 163524u,
    161952u, 160409u, 158896u, 157411u, 155953u, 154523u, 153118u, 151738u,
    150384u, 149053u, 147745u, 146460u, 145198u, 143957u, 142737u, 141537u,
    140358u, 139198u, 138057u, 136935u, 135830u, 134744u, 133674u, 132622u,
    131586u, 130565u, 129561u, 128572u, 127598u, 126639u, 125694u, 124763u,
    123845u, 122941u, 122050u, 121172u, 120307u, 119453u, 118612u, 117783u,
    116965u, 116158u, 115363u, 114578u, 113804u, 113040u, 112286u, 111543u,
    110809u, 110085u, 109370u, 108664u, 107968u, 107280u, 106601u, 105930u,
    105268u, 104614u, 103969u, 103331u, 102701u, 102078u, 101463u, 100856u,
    100256u, 99662u, 99076u, 98497u, 97924u, 97358u, 96798u, 96245u,
    95698u, 95158u, 94623u, 94095u, 93572u, 93055u, 92544u, 92038u,
    91538u, 91043u, 90553u, 90069u, 89590u, 89116u, 88647u, 88183u,
    87724u, 87269u, 86819u, 86374u, 85933u, 85497u, 85065u, 84638u,
    84215u, 83796u, 83381u, 82970u, 82563u, 82161u, 81762u, 81367u,
    80976u, 80588u, 80204u, 79824u, 79448u, 79075u, 78705u, 78339u,
    77976u, 77617u, 77261u, 76908u, 76559u, 76212u, 75869u, 75529u,
    75192u, 74857u, 74526u, 74198u, 73872u, 73550u, 73230u, 72913u,
    72599u, 72287u, 71978u, 71672u, 71368u, 71067u, 70768u, 70472u,
    70179u, 69888u, 69599u, 69312u, 69028u, 68746u, 68467u, 68190u,
    67915u, 67642u, 67372u, 67103u, 66837u, 66573u, 66311u, 66051u
};

static u32 div_round_recip(u32 num, i32 outA) {
    u64 q = ((u64)num * (u64)RECIP_OUTA[outA] + 2147483648ull) >> 32;
    if (q > 255ull) q = 255ull;
    return (u32)q;
}

/*
 * Straight-alpha source-over (plus 4 separable blend modes) in integer math.
 * mode: 0 normal, 1 multiply, 2 screen, 3 add, 4 difference.
 * Fast paths cover the two dominant compositing cases:
 *   - opaque source (sa == 255, normal): direct copy
 *   - opaque destination (da == 255, normal): single div255 lerp per channel
 */
static u32 blend_pixel(u32 dst, i32 sr, i32 sg, i32 sb, i32 sa, i32 mode) {
    i32 dr, dg, db, da, br, bg, bb, inv, outA, numR, numG, numB;
    if (sa <= 0) return dst;
    dr = (i32)(dst & 255u);
    dg = (i32)((dst >> 8) & 255u);
    db = (i32)((dst >> 16) & 255u);
    da = (i32)((dst >> 24) & 255u);
    if (sa >= 255 && mode == 0) return pack_rgba((u32)sr, (u32)sg, (u32)sb, 255);
    if (mode == 0 && da == 255) {
        i32 k = 255 - sa;
        u32 r = div255((u32)(sr * sa + dr * k + 127));
        u32 g = div255((u32)(sg * sa + dg * k + 127));
        u32 b = div255((u32)(sb * sa + db * k + 127));
        return pack_rgba(r, g, b, 255);
    }
    if (mode == 0 && da == 0) {
        return pack_rgba((u32)sr, (u32)sg, (u32)sb, (u32)sa);
    }
    br = sr; bg = sg; bb = sb;
    if (mode == 1) {
        br = (i32)div255((u32)(dr * sr));
        bg = (i32)div255((u32)(dg * sg));
        bb = (i32)div255((u32)(db * sb));
    } else if (mode == 2) {
        br = 255 - (i32)div255((u32)((255 - dr) * (255 - sr)));
        bg = 255 - (i32)div255((u32)((255 - dg) * (255 - sg)));
        bb = 255 - (i32)div255((u32)((255 - db) * (255 - sb)));
    } else if (mode == 3) {
        br = dr + sr; if (br > 255) br = 255;
        bg = dg + sg; if (bg > 255) bg = 255;
        bb = db + sb; if (bb > 255) bb = 255;
    } else if (mode == 4) {
        br = abs_i32(dr - sr);
        bg = abs_i32(dg - sg);
        bb = abs_i32(db - sb);
    }
    inv = 255 - sa;
    outA = sa + (i32)div255((u32)(da * inv + 127));
    if (outA <= 0) return 0;
    if (outA > 255) outA = 255;
    numR = br * sa * 255 + dr * da * inv;
    numG = bg * sa * 255 + dg * da * inv;
    numB = bb * sa * 255 + db * da * inv;
    return pack_rgba(div_round_recip((u32)numR, outA),
                     div_round_recip((u32)numG, outA),
                     div_round_recip((u32)numB, outA),
                     (u32)outA);
}

/* ------------------------------------------------------------------ */
/* Op rasterizers                                                      */
/* ------------------------------------------------------------------ */
static void draw_bg_solid(u32 *fb, i32 w, i32 h, i32 r, i32 g, i32 b, i32 a) {
    u32 px = pack_rgba((u32)r, (u32)g, (u32)b, (u32)a);
    i64 n = (i64)w * (i64)h;
    i64 i;
    if (a >= 255) {
        for (i = 0; i < n; i++) fb[i] = px;
        return;
    }
    for (i = 0; i < n; i++) fb[i] = blend_pixel(fb[i], r, g, b, a, 0);
}

static void draw_bg_gradient(u32 *fb, i32 w, i32 h,
                             i32 r0, i32 g0, i32 b0,
                             i32 r1, i32 g1, i32 b1,
                             i32 dir, i32 a) {
    i32 lut_n, i, x, y;
    if (dir == 0) lut_n = h;           /* vertical: index = y */
    else if (dir == 1) lut_n = w;      /* horizontal: index = x */
    else lut_n = w + h - 1;            /* diagonal: index = x + y */
    if (lut_n > 16384) return;
    {
        i32 denom = (dir == 0) ? (h > 1 ? h - 1 : 1)
                  : (dir == 1) ? (w > 1 ? w - 1 : 1)
                  : (w + h > 2 ? w + h - 2 : 1);
        for (i = 0; i < lut_n; i++) {
            i32 t;
            i32 rr, gg, bb;
            i64 ti;
            if (i >= denom) t = 65536;
            else t = (i32)(((i64)i << 16) / denom);
            ti = t;
            rr = (i32)((i64)r0 + (((i64)(r1 - r0) * ti) >> 16));
            gg = (i32)((i64)g0 + (((i64)(g1 - g0) * ti) >> 16));
            bb = (i32)((i64)b0 + (((i64)(b1 - b0) * ti) >> 16));
            GRAD_LUT[i] = pack_rgba((u32)rr, (u32)gg, (u32)bb, 255);
        }
    }
    if (a >= 255) {
        if (dir == 1) {
            /* horizontal: replicate the 1D LUT row across each scanline */
            for (y = 0; y < h; y++) {
                u32 *row = fb + (i64)y * w;
                for (x = 0; x < w; x++) row[x] = GRAD_LUT[x];
            }
        } else if (dir == 0) {
            for (y = 0; y < h; y++) {
                u32 c = GRAD_LUT[y];
                u32 *row = fb + (i64)y * w;
                for (x = 0; x < w; x++) row[x] = c;
            }
        } else {
            /* diagonal: GRAD_LUT[y + x] cover the full row without bounds checks */
            for (y = 0; y < h; y++) {
                u32 *row = fb + (i64)y * w;
                const u32 *lutRow = GRAD_LUT + y;
                for (x = 0; x < w; x++) row[x] = lutRow[x];
            }
        }
        return;
    }
    if (dir == 1) {
        for (y = 0; y < h; y++) {
            u32 *row = fb + (i64)y * w;
            for (x = 0; x < w; x++) {
                u32 c = GRAD_LUT[x];
                row[x] = blend_pixel(row[x], (i32)(c & 255u), (i32)((c >> 8) & 255u),
                                     (i32)((c >> 16) & 255u), a, 0);
            }
        }
        return;
    }
    for (y = 0; y < h; y++) {
        u32 *row = fb + (i64)y * w;
        if (dir == 0) {
            u32 c = GRAD_LUT[y];
            i32 sr = (i32)(c & 255u), sg = (i32)((c >> 8) & 255u), sb = (i32)((c >> 16) & 255u);
            for (x = 0; x < w; x++) row[x] = blend_pixel(row[x], sr, sg, sb, a, 0);
        } else {
            const u32 *lutRow = GRAD_LUT + y;
            for (x = 0; x < w; x++) {
                u32 c = lutRow[x];
                row[x] = blend_pixel(row[x], (i32)(c & 255u), (i32)((c >> 8) & 255u),
                                     (i32)((c >> 16) & 255u), a, 0);
            }
        }
    }
}

static void draw_rect(u32 *fb, i32 fw, i32 fh,
                      i32 x_q, i32 y_q, i32 w_px, i32 h_px,
                      i32 r, i32 g, i32 b, i32 a, i32 blend) {
    i64 xl, xr, yt, yb;
    i32 px0, px1, py0, py1, px, py;
    i32 fx0, fx1;
    u32 solid;
    if (w_px <= 0 || h_px <= 0 || a <= 0) return;
    xl = (i64)x_q;
    xr = xl + ((i64)w_px << 16);
    yt = (i64)y_q;
    yb = yt + ((i64)h_px << 16);
    px0 = (i32)(xl >> 16);
    px1 = (i32)((xr - 1) >> 16) + 1;
    py0 = (i32)(yt >> 16);
    py1 = (i32)((yb - 1) >> 16) + 1;
    if (px0 < 0) px0 = 0;
    if (py0 < 0) py0 = 0;
    if (px1 > fw) px1 = fw;
    if (py1 > fh) py1 = fh;
    if (px0 >= px1 || py0 >= py1) return;
    /* Columns fully covered horizontally: px*65536 >= xl && (px+1)*65536 <= xr */
    fx0 = (i32)((xl + 65535) >> 16);
    fx1 = (i32)(xr >> 16);
    if (fx0 < px0) fx0 = px0;
    if (fx0 > px1) fx0 = px1;
    if (fx1 < px0) fx1 = px0;
    if (fx1 > px1) fx1 = px1;
    if (fx1 < fx0) fx1 = fx0;
    solid = pack_rgba((u32)r, (u32)g, (u32)b, (u32)a);
    for (py = py0; py < py1; py++) {
        i64 rowt = (i64)py << 16;
        i64 rowb = rowt + 65536;
        i64 ov_y = (yb < rowb ? yb : rowb) - (yt > rowt ? yt : rowt);
        i32 cov_y;
        u32 *row = fb + (i64)py * fw;
        if (ov_y <= 0) continue;
        if (ov_y >= 65536) {
            /* Full-height row: interior columns are fully covered. */
            if (blend == 0 && a >= 255) {
                for (px = fx0; px < fx1; px++) row[px] = solid;
            } else {
                for (px = fx0; px < fx1; px++) row[px] = blend_pixel(row[px], r, g, b, a, blend);
            }
            for (px = px0; px < fx0; px++) {
                i64 colt = (i64)px << 16;
                i64 ov_x = (xr < colt + 65536 ? xr : colt + 65536) - (xl > colt ? xl : colt);
                if (ov_x <= 0) continue;
                {
                    i64 aeff = ((i64)a * ov_x) >> 16;
                    if (aeff <= 0) continue;
                    if (aeff > 255) aeff = 255;
                    row[px] = blend_pixel(row[px], r, g, b, (i32)aeff, blend);
                }
            }
            for (px = fx1; px < px1; px++) {
                i64 colt = (i64)px << 16;
                i64 ov_x = (xr < colt + 65536 ? xr : colt + 65536) - (xl > colt ? xl : colt);
                if (ov_x <= 0) continue;
                {
                    i64 aeff = ((i64)a * ov_x) >> 16;
                    if (aeff <= 0) continue;
                    if (aeff > 255) aeff = 255;
                    row[px] = blend_pixel(row[px], r, g, b, (i32)aeff, blend);
                }
            }
            continue;
        }
        cov_y = (i32)ov_y;
        for (px = px0; px < px1; px++) {
            i64 colt = (i64)px << 16;
            i64 colr = colt + 65536;
            i64 ov_x = (xr < colr ? xr : colr) - (xl > colt ? xl : colt);
            i64 cov, aeff;
            if (ov_x <= 0) continue;
            if (ov_x > 65536) ov_x = 65536;
            cov = (ov_x * (i64)cov_y) >> 16; /* 0..65536 */
            aeff = ((i64)a * cov) >> 16;
            if (aeff <= 0) continue;
            if (aeff > 255) aeff = 255;
            row[px] = blend_pixel(row[px], r, g, b, (i32)aeff, blend);
        }
    }
}

static void draw_circle(u32 *fb, i32 fw, i32 fh,
                        i32 cx_q, i32 cy_q, i32 rad_q,
                        i32 r, i32 g, i32 b, i32 a, i32 blend) {
    i32 px0, px1, py0, py1, px, py;
    if (rad_q <= 0 || a <= 0) return;
    px0 = (i32)(((i64)cx_q - rad_q) >> 16);
    px1 = (i32)(((i64)cx_q + rad_q) >> 16) + 1;
    py0 = (i32)(((i64)cy_q - rad_q) >> 16);
    py1 = (i32)(((i64)cy_q + rad_q) >> 16) + 1;
    if (px0 < 0) px0 = 0;
    if (py0 < 0) py0 = 0;
    if (px1 > fw) px1 = fw;
    if (py1 > fh) py1 = fh;
    if (px0 >= px1 || py0 >= py1) return;
    {
        u64 r_inner = (rad_q > 32768) ? (u64)(rad_q - 32768) : 0ull;
        u64 r_outer = (u64)rad_q + 32768ull;
        u64 r_inner2 = r_inner * r_inner;
        u64 r_outer2 = r_outer * r_outer;
        for (py = py0; py < py1; py++) {
            i64 dy = ((i64)py << 16) + 32768 - (i64)cy_q;
            i64 dy2 = dy * dy;
            u32 *row = fb + (i64)py * fw;
            for (px = px0; px < px1; px++) {
                i64 dx = ((i64)px << 16) + 32768 - (i64)cx_q;
                u64 d2 = (u64)(dx * dx) + (u64)dy2;
                i32 aeff;
                if (d2 >= r_outer2) continue;
                if (d2 <= r_inner2) {
                    /* fully covered interior: skip sqrt entirely */
                    row[px] = blend_pixel(row[px], r, g, b, a, blend);
                    continue;
                }
                {
                    i32 dist = (i32)isqrt64(d2);
                    i32 cov = clamp_q16((i32)((i64)rad_q - dist + 32768));
                    if (cov <= 0) continue;
                    aeff = (i32)(((i64)a * cov) >> 16);
                    if (aeff <= 0) continue;
                    row[px] = blend_pixel(row[px], r, g, b, aeff, blend);
                }
            }
        }
    }
}

static void draw_line(u32 *fb, i32 fw, i32 fh,
                      i32 x0, i32 y0, i32 x1, i32 y1, i32 width_q,
                      i32 r, i32 g, i32 b, i32 a, i32 blend) {
    i32 px0, px1, py0, py1, px, py, halfw;
    i64 vx, vy, len2, len;
    if (width_q <= 0 || a <= 0) return;
    halfw = width_q >> 1;
    px0 = (i32)(((i64)(x0 < x1 ? x0 : x1) - halfw) >> 16);
    px1 = (i32)(((i64)(x0 > x1 ? x0 : x1) + halfw) >> 16) + 2;
    py0 = (i32)(((i64)(y0 < y1 ? y0 : y1) - halfw) >> 16);
    py1 = (i32)(((i64)(y0 > y1 ? y0 : y1) + halfw) >> 16) + 2;
    if (px0 < 0) px0 = 0;
    if (py0 < 0) py0 = 0;
    if (px1 > fw) px1 = fw;
    if (py1 > fh) py1 = fh;
    if (px0 >= px1 || py0 >= py1) return;
    vx = (i64)x1 - (i64)x0;
    vy = (i64)y1 - (i64)y0;
    len2 = vx * vx + vy * vy;
    len = (i64)isqrt64((u64)len2);
    if (len2 == 0) {
        /* Degenerate segment: scan the small cap bbox directly. */
        for (py = py0; py < py1; py++) {
            i64 wy = ((i64)py << 16) + 32768 - (i64)y0;
            u32 *row = fb + (i64)py * fw;
            for (px = px0; px < px1; px++) {
                i64 wx = ((i64)px << 16) + 32768 - (i64)x0;
                i32 dist = (i32)isqrt64((u64)(wx * wx + wy * wy));
                i32 cov = clamp_q16((i32)((i64)halfw - dist + 32768));
                i32 aeff;
                if (cov <= 0) continue;
                aeff = (i32)(((i64)a * cov) >> 16);
                if (aeff <= 0) continue;
                row[px] = blend_pixel(row[px], r, g, b, aeff, blend);
            }
        }
        return;
    }
    {
        /*
         * Capsule scanline: for each row, solve the infinite-strip inequality
         * |(pxq - x0)*vy - wy*vx| <= len*(halfw+0.5) for the pixel span, so we
         * only touch pixels near the segment instead of its whole AABB (which
         * is O(L^2) for diagonal lines). End caps are inside the strip.
         */
        i64 limit = len * ((i64)halfw + 32768);
        i64 vy_abs = vy < 0 ? -vy : vy;
        for (py = py0; py < py1; py++) {
            i64 wy = ((i64)py << 16) + 32768 - (i64)y0;
            i32 xs = px0, xe = px1 - 1;
            u32 *row = fb + (i64)py * fw;
            if (vy_abs != 0) {
                i64 s = (vy < 0) ? (-wy * vx) : (wy * vx);
                i64 minQ = (i64)x0 + (s - limit) / vy_abs;
                i64 maxQ = (i64)x0 + (s + limit) / vy_abs;
                i32 lo = (i32)(minQ >> 16) - 2;
                i32 hi = (i32)(maxQ >> 16) + 2;
                if (lo > xs) xs = lo;
                if (hi < xe) xe = hi;
            }
            if (xs < px0) xs = px0;
            if (xe >= px1) xe = px1 - 1;
            if (xs > xe) continue;
            for (px = xs; px <= xe; px++) {
                i64 wx = ((i64)px << 16) + 32768 - (i64)x0;
                i64 dot = wx * vx + wy * vy;
                i32 dist;
                i32 cov, aeff;
                if (dot <= 0) {
                    i64 d2 = wx * wx + wy * wy;
                    i64 rmax = (i64)halfw + 32768;
                    if (d2 >= rmax * rmax) continue;
                    dist = (i32)isqrt64((u64)d2);
                } else if (dot >= len2) {
                    i64 ex = wx - vx, ey = wy - vy;
                    i64 d2 = ex * ex + ey * ey;
                    i64 rmax = (i64)halfw + 32768;
                    if (d2 >= rmax * rmax) continue;
                    dist = (i32)isqrt64((u64)d2);
                } else {
                    i64 cross = wx * vy - wy * vx;
                    if (cross < 0) cross = -cross;
                    if (cross > limit) continue;
                    dist = (i32)(cross / len);
                }
                cov = clamp_q16((i32)((i64)halfw - dist + 32768));
                if (cov <= 0) continue;
                aeff = (i32)(((i64)a * cov) >> 16);
                if (aeff <= 0) continue;
                row[px] = blend_pixel(row[px], r, g, b, aeff, blend);
            }
        }
    }
}

static void draw_star(u32 *fb, i32 fw, i32 fh,
                      i32 cx, i32 cy, i32 r_out, i32 r_in, i32 points,
                      i32 rot_q, i32 r, i32 g, i32 b, i32 a, i32 blend) {
    i32 n, k, nxs, i, j, minx = 0x7fffffff, maxx = -0x7fffffff;
    i32 miny = 0x7fffffff, maxy = -0x7fffffff;
    i32 px0, px1, py0, py1, py, px;
    if (points < 3) points = 3;
    if (points > 32) points = 32;
    if (r_out <= 0 || a <= 0) return;
    n = points * 2;
    for (k = 0; k < n; k++) {
        i32 rr = (k & 1) ? r_in : r_out;
        i32 ang = rot_q + (i32)(((i64)k * 205887) / points);
        i32 sn = cordic_sin_q16(ang);
        i32 cs = cordic_cos_q16(ang);
        i32 vx = cx + (i32)(((i64)rr * cs) >> 16);
        i32 vy = cy + (i32)(((i64)rr * sn) >> 16);
        POLY_X[k] = vx;
        POLY_Y[k] = vy;
        if ((vx >> 16) < minx) minx = vx >> 16;
        if ((vx >> 16) > maxx) maxx = vx >> 16;
        if ((vy >> 16) < miny) miny = vy >> 16;
        if ((vy >> 16) > maxy) maxy = vy >> 16;
    }
    px0 = minx - 1; px1 = maxx + 2;
    py0 = miny - 1; py1 = maxy + 2;
    if (px0 < 0) px0 = 0;
    if (py0 < 0) py0 = 0;
    if (px1 > fw) px1 = fw;
    if (py1 > fh) py1 = fh;
    if (px0 >= px1 || py0 >= py1) return;
    if (px1 > 8192) px1 = 8192;
    for (py = py0; py < py1; py++) {
        i32 sub, s;
        u32 *row = fb + (i64)py * fw;
        for (px = px0; px < px1; px++) ROW_COV[px] = 0;
        for (sub = 0; sub < 4; sub++) {
            i32 yq = (py << 16) + 8192 + sub * 16384;
            nxs = 0;
            for (i = 0; i < n; i++) {
                i32 jj = (i + 1) % n;
                i32 y1 = POLY_Y[i], y2 = POLY_Y[jj];
                i32 x1, x2;
                if (!((y1 <= yq && y2 > yq) || (y2 <= yq && y1 > yq))) continue;
                x1 = POLY_X[i];
                x2 = POLY_X[jj];
                {
                    i64 num = (i64)x1 + (((i64)(x2 - x1) * (i64)(yq - y1)) / ((i64)y2 - y1));
                    if (nxs < 64) POLY_XS[nxs++] = (i32)num;
                }
            }
            /* insertion sort intersections */
            for (i = 1; i < nxs; i++) {
                i32 key = POLY_XS[i];
                j = i - 1;
                while (j >= 0 && POLY_XS[j] > key) {
                    POLY_XS[j + 1] = POLY_XS[j];
                    j--;
                }
                POLY_XS[j + 1] = key;
            }
            for (i = 0; i + 1 < nxs; i += 2) {
                i32 xa = POLY_XS[i], xb = POLY_XS[i + 1];
                i32 sx0, sx1, spx;
                if (xb <= xa) continue;
                sx0 = xa >> 16;
                sx1 = (xb - 1) >> 16;
                if (sx0 < px0) sx0 = px0;
                if (sx1 >= px1) sx1 = px1 - 1;
                for (spx = sx0; spx <= sx1; spx++) {
                    i64 col_l = (i64)spx << 16;
                    i64 col_r = col_l + 65536;
                    i64 ov = ((i64)xb < col_r ? (i64)xb : col_r) - ((i64)xa > col_l ? (i64)xa : col_l);
                    if (ov > 0) {
                        if (ov > 65536) ov = 65536;
                        ROW_COV[spx] += (i32)ov;
                    }
                }
            }
        }
        for (px = px0; px < px1; px++) {
            i32 cov = ROW_COV[px] >> 2; /* 4 subrows -> Q16 coverage 0..65536 */
            i32 aeff;
            if (cov <= 0) continue;
            if (cov > 65536) cov = 65536;
            aeff = (i32)(((i64)a * cov) >> 16);
            if (aeff <= 0) continue;
            row[px] = blend_pixel(row[px], r, g, b, aeff, blend);
        }
    }
}

static i32 sample_ch(u32 px, i32 shift) { return (i32)((px >> shift) & 255u); }

static void draw_image(u32 *fb, i32 fw, i32 fh,
                       i32 tex_id, i32 x_q, i32 y_q, i32 dw_q, i32 dh_q,
                       i32 alpha, i32 blend, i32 flags,
                       i32 tr, i32 tg, i32 tb) {
    const u32 *tex;
    i32 tw, th, px0, px1, py0, py1, px, py;
    if (tex_id < 0 || tex_id >= MAX_TEX_SLOTS || !TEX_USED[tex_id]) return;
    if (dw_q <= 0 || dh_q <= 0 || alpha <= 0) return;
    tex = (const u32 *)(ulong)TEX_PTR[tex_id];
    tw = TEX_W[tex_id];
    th = TEX_H[tex_id];
    px0 = (i32)((i64)x_q >> 16);
    px1 = (i32)(((i64)x_q + dw_q - 1) >> 16) + 1;
    py0 = (i32)((i64)y_q >> 16);
    py1 = (i32)(((i64)y_q + dh_q - 1) >> 16) + 1;
    if (px0 < 0) px0 = 0;
    if (py0 < 0) py0 = 0;
    if (px1 > fw) px1 = fw;
    if (py1 > fh) py1 = fh;
    if (px0 >= px1 || py0 >= py1) return;
    for (py = py0; py < py1; py++) {
        i64 rowt = (i64)py << 16;
        i64 ov_y = (((i64)y_q + dh_q < rowt + 65536) ? ((i64)y_q + dh_q) : rowt + 65536) - ((y_q > rowt) ? y_q : rowt);
        i32 cov_y;
        u32 *row = fb + (i64)py * fw;
        i32 dst_y_q = (i32)(((i64)py << 16) + 32768 - y_q);
        i32 v_q = (i32)(((i64)dst_y_q * th * 65536) / dh_q); /* Q16 source y */
        if (ov_y <= 0) continue;
        if (ov_y > 65536) ov_y = 65536;
        cov_y = (i32)ov_y;
        for (px = px0; px < px1; px++) {
            i64 colt = (i64)px << 16;
            i64 ov_x = (((i64)x_q + dw_q < colt + 65536) ? ((i64)x_q + dw_q) : colt + 65536) - ((x_q > colt) ? x_q : colt);
            i32 cov, u_q, sx0, sy0, fx, fy, sr, sg, sb, sa, aeff;
            u32 p00, p10, p01, p11;
            if (ov_x <= 0) continue;
            if (ov_x > 65536) ov_x = 65536;
            cov = (i32)((ov_x * (i64)cov_y) >> 16);
            if (cov <= 0) continue;
            u_q = (i32)(((i64)((px << 16) + 32768 - x_q) * tw * 65536) / dw_q);
            if (u_q < 0) u_q = 0;
            if (v_q < 0) v_q = 0;
            sx0 = u_q >> 16;
            sy0 = v_q >> 16;
            fx = u_q & 65535;
            fy = v_q & 65535;
            if (sx0 >= tw) sx0 = tw - 1;
            if (sy0 >= th) sy0 = th - 1;
            if ((flags & 1) || fx == 0 || fy == 0) {
                u32 p = tex[(i64)sy0 * tw + sx0];
                sr = sample_ch(p, 0); sg = sample_ch(p, 8); sb = sample_ch(p, 16); sa = sample_ch(p, 24);
                if (flags & 1) {
                    /* nearest: round to nearest source pixel */
                    i32 nx = (u_q + 32768) >> 16;
                    i32 ny = (v_q + 32768) >> 16;
                    if (nx >= tw) nx = tw - 1;
                    if (ny >= th) ny = th - 1;
                    p = tex[(i64)ny * tw + nx];
                    sr = sample_ch(p, 0); sg = sample_ch(p, 8); sb = sample_ch(p, 16); sa = sample_ch(p, 24);
                }
            } else {
                i32 sx1 = sx0 + 1 < tw ? sx0 + 1 : tw - 1;
                i32 sy1 = sy0 + 1 < th ? sy0 + 1 : th - 1;
                i32 w00, w10, w01, w11;
                p00 = tex[(i64)sy0 * tw + sx0];
                p10 = tex[(i64)sy0 * tw + sx1];
                p01 = tex[(i64)sy1 * tw + sx0];
                p11 = tex[(i64)sy1 * tw + sx1];
                w00 = (i32)(((i64)(65536 - fx) * (65536 - fy)) >> 16);
                w10 = (i32)(((i64)fx * (65536 - fy)) >> 16);
                w01 = (i32)(((i64)(65536 - fx) * fy) >> 16);
                w11 = (i32)(((i64)fx * fy) >> 16);
                sr = (i32)(((i64)sample_ch(p00, 0) * w00 + (i64)sample_ch(p10, 0) * w10 +
                            (i64)sample_ch(p01, 0) * w01 + (i64)sample_ch(p11, 0) * w11) >> 16);
                sg = (i32)(((i64)sample_ch(p00, 8) * w00 + (i64)sample_ch(p10, 8) * w10 +
                            (i64)sample_ch(p01, 8) * w01 + (i64)sample_ch(p11, 8) * w11) >> 16);
                sb = (i32)(((i64)sample_ch(p00, 16) * w00 + (i64)sample_ch(p10, 16) * w10 +
                            (i64)sample_ch(p01, 16) * w01 + (i64)sample_ch(p11, 16) * w11) >> 16);
                sa = (i32)(((i64)sample_ch(p00, 24) * w00 + (i64)sample_ch(p10, 24) * w10 +
                            (i64)sample_ch(p01, 24) * w01 + (i64)sample_ch(p11, 24) * w11) >> 16);
            }
            if (flags & 2) {
                sr = (i32)div255((u32)(sr * tr));
                sg = (i32)div255((u32)(sg * tg));
                sb = (i32)div255((u32)(sb * tb));
            }
            aeff = (i32)div255((u32)(sa * alpha));
            aeff = (i32)(((i64)aeff * cov) >> 16);
            if (aeff <= 0) continue;
            if (aeff > 255) aeff = 255;
            row[px] = blend_pixel(row[px], sr, sg, sb, aeff, blend);
        }
    }
}

/* ------------------------------------------------------------------ */
/* Main frame renderer                                                 */
/* ------------------------------------------------------------------ */
WASM_EXPORT(render_frame)
i32 render_frame(long scene_addr, i32 frame_q16, i32 out_w, i32 out_h) {
    const i32 *hdr;
    i32 sw, sh, n_ops, i;
    u32 *fb;
    if (out_w <= 0 || out_h <= 0 || out_w > MAX_DIM || out_h > MAX_DIM) return -1;
    if ((i64)out_w * (i64)out_h * 4 > (i64)FB_MAX) return -2;
    hdr = (const i32 *)(ulong)scene_addr;
    sw = hdr[0];
    sh = hdr[1];
    n_ops = hdr[5];
    if (sw <= 0 || sh <= 0 || n_ops < 0 || n_ops > 60000) return -3;
    if (32 + (i64)n_ops * 64 > (i64)SCENE_MAX) return -4;
    if (sw != out_w || sh != out_h) return -5;
    fb = (u32 *)(ulong)(ARENA + FB_OFF);
    {
        i32 cleared = 0;
    for (i = 0; i < n_ops; i++) {
        const i32 *op = hdr + 8 + i * 16;
        i32 kind = op[0];
        i32 from = op[1];
        i32 dur = op[2];
        i32 ease = op[3];
        i64 fq = (i64)frame_q16;
        i32 te = 65536;
        if (dur <= 0) continue;
        if (fq < (i64)from || fq >= (i64)from + (i64)dur) continue;
        if (!cleared) {
            /* An opaque full-screen background op overwrites every pixel, so
             * the transparent clear can be skipped entirely. */
            if ((kind == 1 && op[7] >= 255) || (kind == 2 && op[11] >= 255)) {
                cleared = 1;
            } else {
                memset(fb, 0, (ulong)out_w * (ulong)out_h * 4ul);
                cleared = 1;
            }
        }
        {
            i64 loc = fq - (i64)from;
            i64 t = (loc << 16) / (i64)dur;
            if (t < 0) t = 0;
            if (t > 65536) t = 65536;
            te = ease_q16(ease, (i32)t);
        }
        switch (kind) {
            case 1: /* BG_SOLID */
                draw_bg_solid(fb, out_w, out_h, op[4], op[5], op[6], op[7]);
                break;
            case 2: /* BG_GRADIENT */
                draw_bg_gradient(fb, out_w, out_h, op[4], op[5], op[6], op[7], op[8], op[9], op[10], op[11]);
                break;
            case 3: { /* RECT */
                i32 x = lerp_q16(op[4], op[6], te);
                i32 y = lerp_q16(op[5], op[7], te);
                draw_rect(fb, out_w, out_h, x, y, op[8], op[9], op[10], op[11], op[12], op[13], op[14]);
                break;
            }
            case 4: { /* CIRCLE */
                i32 cx = lerp_q16(op[4], op[6], te);
                i32 cy = lerp_q16(op[5], op[7], te);
                i32 rr = lerp_q16(op[8], op[9], te);
                draw_circle(fb, out_w, out_h, cx, cy, rr, op[10], op[11], op[12], op[13], op[14]);
                break;
            }
            case 5: { /* STAR */
                draw_star(fb, out_w, out_h, op[4], op[5], op[6], op[7], op[8], op[9],
                          op[10], op[11], op[12], op[13], op[14]);
                break;
            }
            case 6: { /* LINE */
                draw_line(fb, out_w, out_h, op[4], op[5], op[6], op[7], op[8],
                          op[9], op[10], op[11], op[12], op[13]);
                break;
            }
            case 7: { /* IMAGE */
                draw_image(fb, out_w, out_h, op[4], op[5], op[6], op[7], op[8],
                           op[9], op[10], op[11], op[12], op[13], op[14]);
                break;
            }
            default:
                break;
        }
    }
    if (!cleared) memset(fb, 0, (ulong)out_w * (ulong)out_h * 4ul);
    }
    return 0;
}

/* ------------------------------------------------------------------ */
/* Shared container PTS math (used by @remotion-rattle/media-parser)   */
/* ------------------------------------------------------------------ */

/*
 * Sum of (sample_count * sample_delta) across stts entries.
 * entries = [count0, delta0, count1, delta1, ...], n_entries = number of pairs.
 * Clamped to INT32_MAX.
 */
WASM_EXPORT(stts_total_delta)
i32 stts_total_delta(const i32 *entries, i32 n_entries) {
    i64 total = 0;
    i32 i;
    if (!entries || n_entries <= 0) return 0;
    for (i = 0; i < n_entries; i++) {
        i64 cnt = (i64)entries[i * 2];
        i64 delta = (i64)entries[i * 2 + 1];
        if (cnt <= 0 || delta <= 0) continue;
        total += cnt * delta;
        if (total > 2147483647ll) return 2147483647;
    }
    return (i32)total;
}

/* fps in Q16.16 = (timescale << 16) / sample_delta */
WASM_EXPORT(rational_fps_q16)
i32 rational_fps_q16(i32 timescale, i32 sample_delta) {
    if (timescale <= 0 || sample_delta <= 0) return 0;
    return (i32)(((i64)timescale << 16) / (i64)sample_delta);
}
