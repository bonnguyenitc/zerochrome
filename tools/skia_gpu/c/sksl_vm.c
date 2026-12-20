/*
 * sksl_vm.c - Stack bytecode VM for the SkSL subset compiler in sksl.py.
 * Compiled into librr_skia.so.
 *
 * Instruction layout (32 bytes, shared with Python via struct '<iiii4f'):
 *   struct RRInstr { int32 op; int32 a; int32 b; int32 n; float f[4]; };
 * Values: struct RRVal { float v[4]; int32 n; };  (n = lane count 1..4)
 *
 * Opcodes:
 *   0 CONST   push {f[0..n-1], n}
 *   1 LOAD    push locals[a]
 *   2 STORE   locals[a] = pop
 *   3 UNIFORM push uniforms[a]
 *   4 COORD   push vec2(coord.x, coord.y)
 *   5 POP     discard top
 *   6 ADD     7 SUB   8 MUL   9 DIV   10 MOD
 *   11 NEG    12 NOT
 *   13 LT 14 LE 15 GT 16 GE 17 EQ 18 NE   (scalar operands -> scalar 0/1)
 *   19 AND    20 OR                       (scalar operands -> scalar 0/1)
 *   21 JMP    a = target pc
 *   22 JMP_IF_FALSE a = target pc (pops scalar cond)
 *   23 CALL   a = builtin id, b = nargs, n = result lanes
 *   24 RETURN pop result & halt
 *   25 SWIZZLE a = packed 2-bit channels, n = result lanes
 *   26 CTOR   a = target lanes, b = nargs, n = target lanes
 *   27 DUP    duplicate top
 */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

typedef struct { float v[4]; int32_t n; } RRVal;
typedef struct { int32_t op, a, b, n; float f[4]; } RRInstr;

enum {
    OP_CONST = 0, OP_LOAD = 1, OP_STORE = 2, OP_UNIFORM = 3, OP_COORD = 4, OP_POP = 5,
    OP_ADD = 6, OP_SUB = 7, OP_MUL = 8, OP_DIV = 9, OP_MOD = 10,
    OP_NEG = 11, OP_NOT = 12,
    OP_LT = 13, OP_LE = 14, OP_GT = 15, OP_GE = 16, OP_EQ = 17, OP_NE = 18,
    OP_AND = 19, OP_OR = 20,
    OP_JMP = 21, OP_JMP_IF_FALSE = 22, OP_CALL = 23, OP_RETURN = 24,
    OP_SWIZZLE = 25, OP_CTOR = 26, OP_DUP = 27
};

enum {
    BI_MIX = 0, BI_CLAMP = 1, BI_MIN = 2, BI_MAX = 3, BI_ABS = 4, BI_FLOOR = 5,
    BI_CEIL = 6, BI_FRACT = 7, BI_MOD = 8, BI_SIN = 9, BI_COS = 10, BI_TAN = 11,
    BI_ATAN2 = 12, BI_ATAN = 13, BI_ASIN = 14, BI_ACOS = 15, BI_SQRT = 16,
    BI_POW = 17, BI_EXP = 18, BI_EXP2 = 19, BI_LOG = 20, BI_LOG2 = 21,
    BI_SIGN = 22, BI_ROUND = 23, BI_TRUNC = 24, BI_SATURATE = 25, BI_STEP = 26,
    BI_SMOOTHSTEP = 27, BI_LENGTH = 28, BI_DISTANCE = 29, BI_DOT = 30,
    BI_NORMALIZE = 31, BI_RADIANS = 32, BI_DEGREES = 33
};

#define VM_MAX_STACK 128
#define VM_MAX_LOCALS 128
#define VM_MAX_UNIFORMS 256

static inline float sanitize_f(float x) {
    if (!isfinite(x)) return 0.0f;
    return x;
}

static inline float unary_builtin(int id, float x) {
    switch (id) {
        case BI_ABS: return fabsf(x);
        case BI_FLOOR: return floorf(x);
        case BI_CEIL: return ceilf(x);
        case BI_FRACT: return x - floorf(x);
        case BI_SIN: return sinf(x);
        case BI_COS: return cosf(x);
        case BI_TAN: return tanf(x);
        case BI_ATAN: return atanf(x);
        case BI_ASIN: return asinf(x);
        case BI_ACOS: return acosf(x);
        case BI_SQRT: return sqrtf(x);
        case BI_EXP: return expf(x);
        case BI_EXP2: return exp2f(x);
        case BI_LOG: return logf(x);
        case BI_LOG2: return log2f(x);
        case BI_SIGN: return (x > 0.0f) ? 1.0f : ((x < 0.0f) ? -1.0f : 0.0f);
        case BI_ROUND: return roundf(x);
        case BI_TRUNC: return truncf(x);
        case BI_SATURATE: return x < 0.0f ? 0.0f : (x > 1.0f ? 1.0f : x);
        case BI_RADIANS: return x * 0.017453292519943295f;
        case BI_DEGREES: return x * 57.29577951308232f;
        default: return x;
    }
}

static inline float binary_builtin(int id, float x, float y) {
    switch (id) {
        case BI_MIN: return x < y ? x : y;
        case BI_MAX: return x > y ? x : y;
        case BI_MOD: return x - y * floorf(x / y);
        case BI_ATAN2: return atan2f(x, y); /* note: call passes (y, x) stored in order; compiler stores args as (y,x) for atan2? handled below */
        case BI_POW: return powf(x, y);
        case BI_STEP: return (y < x) ? 0.0f : 1.0f; /* x = edge, y = value */
        default: return 0.0f;
    }
}

typedef struct {
    const RRInstr* code;
    int ncode;
    const RRVal* uniforms;
    int nuniforms;
    RRVal st[VM_MAX_STACK];
    RRVal loc[VM_MAX_LOCALS];
    int sp;
} VM;

static int vm_run(VM* vm, float cx, float cy, RRVal* out) {
    const RRInstr* code = vm->code;
    int ncode = vm->ncode;
    int pc = 0;
    while (pc >= 0 && pc < ncode) {
        const RRInstr* in = &code[pc++];
        switch (in->op) {
            case OP_CONST: {
                if (vm->sp >= VM_MAX_STACK) return -1;
                RRVal r; r.n = in->n;
                if (r.n < 1 || r.n > 4) return -1;
                r.v[0] = in->f[0]; r.v[1] = in->f[1]; r.v[2] = in->f[2]; r.v[3] = in->f[3];
                vm->st[vm->sp++] = r;
                break;
            }
            case OP_LOAD: {
                if (in->a < 0 || in->a >= VM_MAX_LOCALS) return -1;
                if (vm->sp >= VM_MAX_STACK) return -1;
                vm->st[vm->sp++] = vm->loc[in->a];
                break;
            }
            case OP_STORE: {
                if (in->a < 0 || in->a >= VM_MAX_LOCALS) return -1;
                if (vm->sp < 1) return -1;
                vm->loc[in->a] = vm->st[--vm->sp];
                break;
            }
            case OP_UNIFORM: {
                if (in->a < 0 || in->a >= vm->nuniforms || in->a >= VM_MAX_UNIFORMS) return -8;
                if (vm->sp >= VM_MAX_STACK) return -1;
                vm->st[vm->sp++] = vm->uniforms[in->a];
                break;
            }
            case OP_COORD: {
                if (vm->sp >= VM_MAX_STACK) return -1;
                RRVal r; r.n = 2; r.v[0] = cx; r.v[1] = cy; r.v[2] = 0.0f; r.v[3] = 0.0f;
                vm->st[vm->sp++] = r;
                break;
            }
            case OP_POP: {
                if (vm->sp < 1) return -1;
                vm->sp--;
                break;
            }
            case OP_DUP: {
                if (vm->sp < 1 || vm->sp >= VM_MAX_STACK) return -1;
                vm->st[vm->sp] = vm->st[vm->sp - 1];
                vm->sp++;
                break;
            }
            case OP_ADD: case OP_SUB: case OP_MUL: case OP_DIV: case OP_MOD: {
                if (vm->sp < 2) return -1;
                RRVal b = vm->st[--vm->sp];
                RRVal a = vm->st[--vm->sp];
                if (a.n < 1 || a.n > 4 || b.n < 1 || b.n > 4) return -2;
                if (a.n != b.n && a.n != 1 && b.n != 1) return -2;
                int nr = a.n > b.n ? a.n : b.n;
                RRVal r; r.n = nr;
                for (int i = 0; i < nr; i++) {
                    float x = a.v[a.n == 1 ? 0 : i];
                    float y = b.v[b.n == 1 ? 0 : i];
                    float z = 0.0f;
                    switch (in->op) {
                        case OP_ADD: z = x + y; break;
                        case OP_SUB: z = x - y; break;
                        case OP_MUL: z = x * y; break;
                        case OP_DIV: z = x / y; break;
                        case OP_MOD: z = x - y * floorf(x / y); break;
                    }
                    r.v[i] = z;
                }
                for (int i = nr; i < 4; i++) r.v[i] = 0.0f;
                vm->st[vm->sp++] = r;
                break;
            }
            case OP_NEG: {
                if (vm->sp < 1) return -1;
                RRVal a = vm->st[vm->sp - 1];
                if (a.n < 1 || a.n > 4) return -2;
                for (int i = 0; i < a.n; i++) a.v[i] = -a.v[i];
                vm->st[vm->sp - 1] = a;
                break;
            }
            case OP_NOT: {
                if (vm->sp < 1) return -1;
                RRVal a = vm->st[vm->sp - 1];
                if (a.n != 1) return -3;
                a.v[0] = (a.v[0] == 0.0f) ? 1.0f : 0.0f;
                vm->st[vm->sp - 1] = a;
                break;
            }
            case OP_LT: case OP_LE: case OP_GT: case OP_GE: case OP_EQ: case OP_NE:
            case OP_AND: case OP_OR: {
                if (vm->sp < 2) return -1;
                RRVal b = vm->st[--vm->sp];
                RRVal a = vm->st[--vm->sp];
                if (a.n != 1 || b.n != 1) return -3;
                float x = a.v[0], y = b.v[0], z = 0.0f;
                int t = 0;
                switch (in->op) {
                    case OP_LT: t = x < y; break;
                    case OP_LE: t = x <= y; break;
                    case OP_GT: t = x > y; break;
                    case OP_GE: t = x >= y; break;
                    case OP_EQ: t = x == y; break;
                    case OP_NE: t = x != y; break;
                    case OP_AND: t = (x != 0.0f) && (y != 0.0f); break;
                    case OP_OR: t = (x != 0.0f) || (y != 0.0f); break;
                }
                z = t ? 1.0f : 0.0f;
                RRVal r; r.n = 1; r.v[0] = z; r.v[1] = r.v[2] = r.v[3] = 0.0f;
                vm->st[vm->sp++] = r;
                break;
            }
            case OP_JMP: {
                int t = in->a;
                if (t < 0 || t >= ncode) return -1;
                pc = t;
                break;
            }
            case OP_JMP_IF_FALSE: {
                if (vm->sp < 1) return -1;
                RRVal c = vm->st[--vm->sp];
                if (c.n != 1) return -3;
                if (c.v[0] == 0.0f) {
                    int t = in->a;
                    if (t < 0 || t >= ncode) return -1;
                    pc = t;
                }
                break;
            }
            case OP_SWIZZLE: {
                if (vm->sp < 1) return -1;
                RRVal base = vm->st[--vm->sp];
                if (base.n < 2 || base.n > 4) return -5;
                if (in->n < 1 || in->n > 4) return -5;
                RRVal r; r.n = in->n;
                for (int k = 0; k < in->n; k++) {
                    int ch = (in->a >> (2 * k)) & 3;
                    if (ch >= base.n) return -5;
                    r.v[k] = base.v[ch];
                }
                for (int k = in->n; k < 4; k++) r.v[k] = 0.0f;
                vm->st[vm->sp++] = r;
                break;
            }
            case OP_CTOR: {
                int target = in->a;
                int nargs = in->b;
                if (target < 1 || target > 4 || nargs < 1 || nargs > 4) return -6;
                if (vm->sp < nargs) return -1;
                RRVal args[4];
                for (int k = nargs - 1; k >= 0; k--) args[k] = vm->st[--vm->sp];
                RRVal r; r.n = target;
                for (int k = 0; k < 4; k++) r.v[k] = 0.0f;
                if (nargs == 1) {
                    RRVal a = args[0];
                    if (a.n < 1 || a.n > 4) return -6;
                    if (a.n == 1) {
                        for (int k = 0; k < target; k++) r.v[k] = a.v[0];
                    } else if (a.n >= target) {
                        for (int k = 0; k < target; k++) r.v[k] = a.v[k];
                    } else if (a.n + 1 == target) {
                        for (int k = 0; k < a.n; k++) r.v[k] = a.v[k];
                        r.v[a.n] = 1.0f;
                    } else {
                        return -6;
                    }
                } else {
                    int total = 0;
                    for (int k = 0; k < nargs; k++) {
                        if (args[k].n < 1 || args[k].n > 4) return -6;
                        if (total + args[k].n > 4) return -6;
                        for (int j = 0; j < args[k].n; j++) r.v[total + j] = args[k].v[j];
                        total += args[k].n;
                    }
                    if (total != target) return -6;
                }
                vm->st[vm->sp++] = r;
                break;
            }
            case OP_CALL: {
                int bid = in->a;
                int nargs = in->b;
                if (nargs < 1 || nargs > 3) return -7;
                if (vm->sp < nargs) return -1;
                RRVal args[3];
                for (int k = nargs - 1; k >= 0; k--) args[k] = vm->st[--vm->sp];
                RRVal r; r.n = in->n;
                for (int k = 0; k < 4; k++) r.v[k] = 0.0f;
                if (r.n < 1 || r.n > 4) return -7;
                if (bid == BI_LENGTH || bid == BI_DOT) {
                    if (nargs != 1 && bid == BI_LENGTH) return -7;
                    if (nargs != 2 && bid == BI_DOT) return -7;
                    if (bid == BI_LENGTH) {
                        RRVal a = args[0];
                        if (a.n < 1 || a.n > 4) return -2;
                        float s = 0.0f;
                        for (int i = 0; i < a.n; i++) s += a.v[i] * a.v[i];
                        r.n = 1; r.v[0] = (a.n == 1) ? fabsf(a.v[0]) : sqrtf(s);
                    } else {
                        RRVal a = args[0], b = args[1];
                        if (a.n != b.n || a.n < 1 || a.n > 4) return -2;
                        float s = 0.0f;
                        for (int i = 0; i < a.n; i++) s += a.v[i] * b.v[i];
                        r.n = 1; r.v[0] = s;
                    }
                } else if (bid == BI_DISTANCE) {
                    if (nargs != 2) return -7;
                    RRVal a = args[0], b = args[1];
                    if (a.n != b.n || a.n < 1 || a.n > 4) return -2;
                    float s = 0.0f;
                    for (int i = 0; i < a.n; i++) { float d = a.v[i] - b.v[i]; s += d * d; }
                    r.n = 1; r.v[0] = (a.n == 1) ? fabsf(a.v[0] - b.v[0]) : sqrtf(s);
                } else if (bid == BI_NORMALIZE) {
                    if (nargs != 1) return -7;
                    RRVal a = args[0];
                    if (a.n < 1 || a.n > 4) return -2;
                    float s = 0.0f;
                    for (int i = 0; i < a.n; i++) s += a.v[i] * a.v[i];
                    float len = sqrtf(s);
                    r.n = (a.n == 1) ? 1 : a.n;
                    if (a.n == 1) {
                        r.v[0] = (a.v[0] > 0.0f) ? 1.0f : ((a.v[0] < 0.0f) ? -1.0f : 0.0f);
                    } else if (len > 0.0f) {
                        for (int i = 0; i < a.n; i++) r.v[i] = a.v[i] / len;
                    }
                } else if (bid == BI_MIX) {
                    if (nargs != 3) return -7;
                    RRVal a = args[0], b = args[1], t = args[2];
                    int na = a.n, nb = b.n, nt = t.n;
                    if (na != nb) return -2;
                    if (nt != 1 && nt != na) return -2;
                    r.n = na;
                    for (int i = 0; i < na; i++) {
                        float ti = t.v[nt == 1 ? 0 : i];
                        r.v[i] = a.v[i] * (1.0f - ti) + b.v[i] * ti;
                    }
                } else if (bid == BI_CLAMP) {
                    if (nargs != 3) return -7;
                    RRVal x = args[0], lo = args[1], hi = args[2];
                    int nx = x.n;
                    if ((lo.n != 1 && lo.n != nx) || (hi.n != 1 && hi.n != nx)) return -2;
                    r.n = nx;
                    for (int i = 0; i < nx; i++) {
                        float v = x.v[i];
                        float l = lo.v[lo.n == 1 ? 0 : i];
                        float h = hi.v[hi.n == 1 ? 0 : i];
                        r.v[i] = v < l ? l : (v > h ? h : v);
                    }
                } else if (bid == BI_SMOOTHSTEP) {
                    if (nargs != 3) return -7;
                    RRVal e0 = args[0], e1 = args[1], x = args[2];
                    int nx = x.n;
                    if ((e0.n != 1 && e0.n != nx) || (e1.n != 1 && e1.n != nx)) return -2;
                    r.n = nx;
                    for (int i = 0; i < nx; i++) {
                        float a = e0.v[e0.n == 1 ? 0 : i];
                        float b = e1.v[e1.n == 1 ? 0 : i];
                        float v = x.v[i];
                        float d = b - a;
                        float t;
                        if (fabsf(d) < 1e-12f) t = (v >= a) ? 1.0f : 0.0f;
                        else { t = (v - a) / d; t = t < 0.0f ? 0.0f : (t > 1.0f ? 1.0f : t); }
                        r.v[i] = t * t * (3.0f - 2.0f * t);
                    }
                } else if (nargs == 1 && (bid == BI_ABS || bid == BI_FLOOR || bid == BI_CEIL ||
                           bid == BI_FRACT || bid == BI_SIN || bid == BI_COS || bid == BI_TAN ||
                           bid == BI_ATAN || bid == BI_ASIN || bid == BI_ACOS || bid == BI_SQRT ||
                           bid == BI_EXP || bid == BI_EXP2 || bid == BI_LOG || bid == BI_LOG2 ||
                           bid == BI_SIGN || bid == BI_ROUND || bid == BI_TRUNC || bid == BI_SATURATE ||
                           bid == BI_RADIANS || bid == BI_DEGREES)) {
                    RRVal a = args[0];
                    if (a.n < 1 || a.n > 4) return -2;
                    r.n = a.n;
                    for (int i = 0; i < a.n; i++) r.v[i] = unary_builtin(bid, a.v[i]);
                } else if (nargs == 2 && (bid == BI_MIN || bid == BI_MAX || bid == BI_MOD ||
                           bid == BI_ATAN2 || bid == BI_POW || bid == BI_STEP)) {
                    RRVal a = args[0], b = args[1];
                    if (a.n < 1 || a.n > 4 || b.n < 1 || b.n > 4) return -2;
                    if (a.n != b.n && a.n != 1 && b.n != 1) return -2;
                    int nr = a.n > b.n ? a.n : b.n;
                    r.n = nr;
                    for (int i = 0; i < nr; i++) {
                        float x = a.v[a.n == 1 ? 0 : i];
                        float y = b.v[b.n == 1 ? 0 : i];
                        if (bid == BI_MIN) r.v[i] = x < y ? x : y;
                        else if (bid == BI_MAX) r.v[i] = x > y ? x : y;
                        else if (bid == BI_MOD) r.v[i] = x - y * floorf(x / y);
                        else if (bid == BI_ATAN2) r.v[i] = atan2f(x, y);
                        else if (bid == BI_POW) r.v[i] = powf(x, y);
                        else if (bid == BI_STEP) r.v[i] = (y < x) ? 0.0f : 1.0f;
                    }
                } else {
                    return -7;
                }
                if (vm->sp >= VM_MAX_STACK) return -1;
                vm->st[vm->sp++] = r;
                break;
            }
            case OP_RETURN: {
                if (vm->sp < 1) return -1;
                *out = vm->st[--vm->sp];
                return 0;
            }
            default:
                return -1;
        }
    }
    return -1; /* fell off end without RETURN */
}

int rr_sksl_eval_pixel(const void* code_bytes, int ncode,
                       const void* uniforms_bytes, int nuniforms,
                       float cx, float cy, float* out4, int* out_n) {
    VM vm;
    memset(&vm, 0, sizeof(vm));
    vm.code = (const RRInstr*)code_bytes;
    vm.ncode = ncode;
    vm.uniforms = (const RRVal*)uniforms_bytes;
    vm.nuniforms = nuniforms;
    if (!code_bytes || ncode <= 0) return -1;
    if (nuniforms > VM_MAX_UNIFORMS) return -8;
    RRVal out;
    out.n = 0; out.v[0] = out.v[1] = out.v[2] = out.v[3] = 0.0f;
    int rc = vm_run(&vm, cx, cy, &out);
    if (rc != 0) return rc;
    if (out.n < 1 || out.n > 4) return -2;
    if (out4) for (int i = 0; i < 4; i++) out4[i] = out.v[i];
    if (out_n) *out_n = out.n;
    return 0;
}

int rr_sksl_render(const void* code_bytes, int ncode,
                   const void* uniforms_bytes, int nuniforms,
                   int w, int h, const float* mat6, uint8_t* out_rgba) {
    if (!code_bytes || ncode <= 0 || w <= 0 || h <= 0 || !out_rgba) return -1;
    if (nuniforms > VM_MAX_UNIFORMS) return -8;
    VM vm;
    memset(&vm, 0, sizeof(vm));
    vm.code = (const RRInstr*)code_bytes;
    vm.ncode = ncode;
    vm.uniforms = (const RRVal*)uniforms_bytes;
    vm.nuniforms = nuniforms;
    float m0 = 1.0f, m1 = 0.0f, m2 = 0.0f, m3 = 1.0f, m4 = 0.0f, m5 = 0.0f;
    if (mat6) {
        m0 = mat6[0]; m1 = mat6[1]; m2 = mat6[2];
        m3 = mat6[3]; m4 = mat6[4]; m5 = mat6[5];
    }
    for (int y = 0; y < h; y++) {
        for (int x = 0; x < w; x++) {
            float px = (float)x + 0.5f;
            float py = (float)y + 0.5f;
            float cx = m0 * px + m2 * py + m4;
            float cy = m1 * px + m3 * py + m5;
            vm.sp = 0;
            RRVal out;
            out.n = 0; out.v[0] = out.v[1] = out.v[2] = out.v[3] = 0.0f;
            int rc = vm_run(&vm, cx, cy, &out);
            if (rc != 0) return rc;
            float rgba[4];
            if (out.n == 4) { rgba[0] = out.v[0]; rgba[1] = out.v[1]; rgba[2] = out.v[2]; rgba[3] = out.v[3]; }
            else if (out.n == 3) { rgba[0] = out.v[0]; rgba[1] = out.v[1]; rgba[2] = out.v[2]; rgba[3] = 1.0f; }
            else if (out.n == 2) { rgba[0] = out.v[0]; rgba[1] = out.v[0]; rgba[2] = out.v[0]; rgba[3] = out.v[1]; }
            else { rgba[0] = out.v[0]; rgba[1] = out.v[0]; rgba[2] = out.v[0]; rgba[3] = 1.0f; }
            size_t o = ((size_t)y * (size_t)w + (size_t)x) * 4;
            for (int k = 0; k < 4; k++) {
                float v = rgba[k];
                if (!(v >= 0.0f)) v = 0.0f;
                if (v > 1.0f) v = 1.0f;
                out_rgba[o + k] = (uint8_t)(v * 255.0f + 0.5f);
            }
        }
    }
    return 0;
}
