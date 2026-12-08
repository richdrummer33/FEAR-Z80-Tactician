/*
 * Cylindrical 360-degree panorama tracer for the panorama-lattice bake.
 *
 * Reads the triangle soup from gltf_to_soup.py and a node list, and writes one
 * W x H panorama per node as a binary PPM (sRGB, supersampled):
 *
 *   column x looks along yaw 2*pi*(x+0.5)/W, clockwise from +X (so panning
 *   right moves to larger x); row y has slope (cy - (y+0.5)) / f with
 *   f = W / (2*pi), the focal length at which a cylinder W pixels round is
 *   undistorted at the horizon. No pitch: a node's eye height changes where
 *   the horizon falls only through cy.
 *
 * Shading (one bounce of nothing; this is a baked look, not a GI solver):
 *   texel (nearest, Doom-style)
 *     * (material ambient * AO + sun * max(0, n.L) * shadow ray)
 *   fullbright materials skip the light. Then logarithmic distance fog:
 *     f = ln(1 + d/d0) / ln(1 + dmax/d0), clamped to 1 at dmax,
 *   mixed toward the fog colour. Everything past dmax is fog: the bake's
 *   horizon. Rays that hit nothing see the sky (not fogged).
 *
 * Usage: pano_trace SOUP NODES OUTDIR [options]
 *   NODES: lines "name x y z cy"
 *   -w W -h H -ss N        panorama size (640 x 152), N x N supersamples
 *   -sun az,el,strength    degrees; az clockwise-from-+X like the columns
 *   -suncol r,g,b  -ambcol r,g,b  -fogcol r,g,b   (0..1)
 *   -fog d0,dmax  -ao radius,strength,count  -exposure k (lit surfaces only)
 *   -gamma g               tone curve on the output: > 1 deepens the darks
 */
#define _GNU_SOURCE
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif
typedef struct { float x, y, z; } v3;
static v3 V(float x, float y, float z) { v3 r = {x, y, z}; return r; }
static v3 sub(v3 a, v3 b) { return V(a.x - b.x, a.y - b.y, a.z - b.z); }
static v3 add(v3 a, v3 b) { return V(a.x + b.x, a.y + b.y, a.z + b.z); }
static v3 mul(v3 a, float s) { return V(a.x * s, a.y * s, a.z * s); }
static float dot(v3 a, v3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
static v3 cross(v3 a, v3 b) { return V(a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x); }
static v3 norm(v3 a) { float l = sqrtf(dot(a, a)); return l > 0 ? mul(a, 1.0f / l) : a; }

typedef struct { float ambient; uint32_t fullbright, w, h; uint8_t *rgb; } mat_t;
typedef struct { v3 p[3]; float uv[6]; uint32_t m; v3 n; } tri_t;
typedef struct { v3 lo, hi; int left, count, first; } bnode_t;  /* count>0: leaf */

static mat_t *g_mat; static uint32_t g_nmat;
static tri_t *g_tri; static uint32_t g_ntri;
static int *g_idx; static bnode_t *g_bvh; static int g_nb;

static void die(const char *m) { fprintf(stderr, "pano_trace: %s\n", m); exit(1); }

static void load_soup(const char *path) {
    FILE *f = fopen(path, "rb"); char magic[8];
    if (!f || fread(magic, 1, 8, f) != 8 || memcmp(magic, "PSOUP1", 6)) die("bad soup");
    if (fread(&g_nmat, 4, 1, f) != 1 || fread(&g_ntri, 4, 1, f) != 1) die("short soup");
    g_mat = calloc(g_nmat, sizeof *g_mat);
    for (uint32_t i = 0; i < g_nmat; ++i) {
        mat_t *m = &g_mat[i];
        if (fread(&m->ambient, 4, 1, f) != 1 || fread(&m->fullbright, 4, 1, f) != 1 ||
            fread(&m->w, 4, 1, f) != 1 || fread(&m->h, 4, 1, f) != 1) die("short mat");
        m->rgb = malloc((size_t)m->w * m->h * 3);
        if (fread(m->rgb, 3, (size_t)m->w * m->h, f) != (size_t)m->w * m->h) die("short tex");
    }
    g_tri = calloc(g_ntri, sizeof *g_tri);
    for (uint32_t i = 0; i < g_ntri; ++i) {
        float p[9]; tri_t *t = &g_tri[i];
        if (fread(p, 4, 9, f) != 9 || fread(t->uv, 4, 6, f) != 6 || fread(&t->m, 4, 1, f) != 1) die("short tri");
        for (int k = 0; k < 3; ++k) t->p[k] = V(p[3 * k], p[3 * k + 1], p[3 * k + 2]);
        t->n = norm(cross(sub(t->p[1], t->p[0]), sub(t->p[2], t->p[0])));
        if (t->m >= g_nmat) t->m = g_nmat - 1;
    }
    fclose(f);
}

/* ---- BVH: median split on the longest axis of centroid bounds ---- */
static float cen(int i, int ax) {
    tri_t *t = &g_tri[i];
    float *a = &t->p[0].x, *b = &t->p[1].x, *c = &t->p[2].x;
    return a[ax] + b[ax] + c[ax];
}
static int g_ax;
static int cmp_ax(const void *a, const void *b) {
    float x = cen(*(const int *)a, g_ax), y = cen(*(const int *)b, g_ax);
    return x < y ? -1 : x > y;
}
static int build(int first, int count) {
    int me = g_nb++;
    bnode_t *n = &g_bvh[me];
    v3 lo = V(1e30f, 1e30f, 1e30f), hi = V(-1e30f, -1e30f, -1e30f);
    for (int i = first; i < first + count; ++i)
        for (int k = 0; k < 3; ++k) {
            v3 p = g_tri[g_idx[i]].p[k];
            lo = V(fminf(lo.x, p.x), fminf(lo.y, p.y), fminf(lo.z, p.z));
            hi = V(fmaxf(hi.x, p.x), fmaxf(hi.y, p.y), fmaxf(hi.z, p.z));
        }
    n->lo = lo; n->hi = hi; n->first = first;
    if (count <= 4) { n->count = count; n->left = -1; return me; }
    v3 d = sub(hi, lo);
    g_ax = d.x > d.y ? (d.x > d.z ? 0 : 2) : (d.y > d.z ? 1 : 2);
    qsort(g_idx + first, count, sizeof(int), cmp_ax);
    int half = count / 2;
    n->count = 0;
    int l = build(first, half);
    build(first + half, count - half);
    g_bvh[me].left = l;
    return me;
}

typedef struct { float t, u, v; int tri; } hit_t;
static int *g_right;   /* right child of each inner node (link_right) */

static int box_hit(const bnode_t *n, v3 o, v3 inv, float tmax) {
    float t0 = 0, t1 = tmax;
    const float *lo = &n->lo.x, *hi = &n->hi.x, *oo = &o.x, *ii = &inv.x;
    for (int a = 0; a < 3; ++a) {
        float ta = (lo[a] - oo[a]) * ii[a], tb = (hi[a] - oo[a]) * ii[a];
        if (ta > tb) { float s = ta; ta = tb; tb = s; }
        if (ta > t0) t0 = ta;
        if (tb < t1) t1 = tb;
        if (t0 > t1) return 0;
    }
    return 1;
}

/* Nearest hit within tmax; any_hit stops at the first. */
static int trace(v3 o, v3 d, float tmax, hit_t *h, int any_hit) {
    v3 inv = V(1.0f / (fabsf(d.x) > 1e-9f ? d.x : 1e-9f), 1.0f / (fabsf(d.y) > 1e-9f ? d.y : 1e-9f),
               1.0f / (fabsf(d.z) > 1e-9f ? d.z : 1e-9f));
    int stack[64], sp = 0, found = 0;
    h->t = tmax;
    stack[sp++] = 0;
    while (sp) {
        const bnode_t *n = &g_bvh[stack[--sp]];
        if (!box_hit(n, o, inv, h->t)) continue;
        if (n->count) {
            for (int i = n->first; i < n->first + n->count; ++i) {
                tri_t *t = &g_tri[g_idx[i]];
                v3 e1 = sub(t->p[1], t->p[0]), e2 = sub(t->p[2], t->p[0]);
                v3 pv = cross(d, e2);
                float det = dot(e1, pv);
                if (fabsf(det) < 1e-9f) continue;
                float id = 1.0f / det;
                v3 tv = sub(o, t->p[0]);
                float u = dot(tv, pv) * id;
                if (u < 0 || u > 1) continue;
                v3 qv = cross(tv, e1);
                float v = dot(d, qv) * id;
                if (v < 0 || u + v > 1) continue;
                float tt = dot(e2, qv) * id;
                if (tt > 1e-3f && tt < h->t) {
                    h->t = tt; h->u = u; h->v = v; h->tri = g_idx[i]; found = 1;
                    if (any_hit) return 1;
                }
            }
        } else {
            stack[sp++] = g_right[(int)(n - g_bvh)];
            stack[sp++] = n->left;
        }
    }
    return found;
}
static void link_right(void) {
    /* Recompute right children: in build(), the right child is created right
     * after the left subtree finishes, i.e. at index (left + size(left)). */
    int *size = calloc(g_nb, sizeof(int));
    g_right = calloc(g_nb, sizeof(int));
    for (int i = g_nb - 1; i >= 0; --i) {
        if (g_bvh[i].count) { size[i] = 1; continue; }
        int l = g_bvh[i].left, r = l + size[l];
        g_right[i] = r;
        size[i] = 1 + size[l] + size[r];
    }
    free(size);
}

/* ---- shading ---- */
static float g_sun_dir[3], g_sun_k = 1.2f;
static float g_suncol[3] = {1.0f, 0.86f, 0.66f}, g_ambcol[3] = {0.92f, 0.95f, 1.0f};
static float g_fogcol[3] = {0.07f, 0.065f, 0.06f};
static float g_fog_d0 = 160, g_fog_max = 1400, g_exposure = 1.0f, g_gamma = 1.0f;
static float g_ao_r = 40, g_ao_k = 0.55f; static int g_ao_n = 12;
static v3 g_ao_dir[64];

static void sky(v3 d, float *c) {
    float e = d.z > 0 ? d.z : 0;
    float hz[3] = {0.80f, 0.84f, 0.90f}, zn[3] = {0.36f, 0.52f, 0.82f};
    v3 s = V(g_sun_dir[0], g_sun_dir[1], g_sun_dir[2]);
    float g = dot(d, s); g = g > 0 ? powf(g, 64.0f) : 0;
    for (int k = 0; k < 3; ++k) c[k] = hz[k] + (zn[k] - hz[k]) * sqrtf(e) + g * 0.5f;
}

static void shade(v3 o, v3 d, float *c) {
    hit_t h;
    if (!trace(o, d, 1e9f, &h, 0)) { sky(d, c); return; }
    if (h.t >= g_fog_max) { memcpy(c, g_fogcol, sizeof g_fogcol); return; }
    tri_t *t = &g_tri[h.tri];
    mat_t *m = &g_mat[t->m];
    float w0 = 1 - h.u - h.v;
    float u = w0 * t->uv[0] + h.u * t->uv[2] + h.v * t->uv[4];
    float v = w0 * t->uv[1] + h.u * t->uv[3] + h.v * t->uv[5];
    int tx = (int)floorf(u * m->w), ty = (int)floorf(v * m->h);
    tx %= (int)m->w; if (tx < 0) tx += m->w;
    ty %= (int)m->h; if (ty < 0) ty += m->h;
    const uint8_t *px = &m->rgb[((size_t)ty * m->w + tx) * 3];
    float L[3] = {1, 1, 1};
    if (!m->fullbright) {
        v3 n = t->n;
        if (dot(n, d) > 0) n = mul(n, -1);
        v3 p = add(o, mul(d, h.t));
        v3 po = add(p, mul(n, 0.05f));
        float ao = 1;
        if (g_ao_n && g_ao_k > 0) {
            v3 a = fabsf(n.z) < 0.9f ? V(0, 0, 1) : V(1, 0, 0);
            v3 tx3 = norm(cross(a, n)), ty3 = cross(n, tx3);
            int occ = 0; hit_t hh;
            for (int k = 0; k < g_ao_n; ++k) {
                v3 r = add(add(mul(tx3, g_ao_dir[k].x), mul(ty3, g_ao_dir[k].y)), mul(n, g_ao_dir[k].z));
                occ += trace(po, r, g_ao_r, &hh, 1);
            }
            ao = 1 - g_ao_k * (float)occ / g_ao_n;
        }
        v3 s = V(g_sun_dir[0], g_sun_dir[1], g_sun_dir[2]);
        float ndl = dot(n, s), sun = 0;
        if (ndl > 0) { hit_t hh; sun = trace(po, s, 1e9f, &hh, 1) ? 0 : ndl * g_sun_k; }
        for (int k = 0; k < 3; ++k) L[k] = m->ambient * ao * g_ambcol[k] + sun * g_suncol[k];
    }
    float f = logf(1 + h.t / g_fog_d0) / logf(1 + g_fog_max / g_fog_d0);
    if (f > 1) f = 1;
    for (int k = 0; k < 3; ++k) {
        float x = px[k] / 255.0f * L[k] * g_exposure;
        if (x > 1) x = 1;
        c[k] = x + (g_fogcol[k] - x) * f;
    }
}

static void parse3(const char *s, float *o) { if (sscanf(s, "%f,%f,%f", &o[0], &o[1], &o[2]) != 3) die("bad triple"); }

int main(int argc, char **argv) {
    if (argc < 4) die("usage: pano_trace SOUP NODES OUTDIR [options]");
    int W = 640, H = 152, SS = 2;
    float az = -20, el = 24;
    for (int i = 4; i < argc; ++i) {
        const char *o = argv[i], *v = i + 1 < argc ? argv[i + 1] : "";
        if (!strcmp(o, "-w")) W = atoi(v);
        else if (!strcmp(o, "-h")) H = atoi(v);
        else if (!strcmp(o, "-ss")) SS = atoi(v);
        else if (!strcmp(o, "-sun")) { if (sscanf(v, "%f,%f,%f", &az, &el, &g_sun_k) < 2) die("-sun"); }
        else if (!strcmp(o, "-suncol")) parse3(v, g_suncol);
        else if (!strcmp(o, "-ambcol")) parse3(v, g_ambcol);
        else if (!strcmp(o, "-fogcol")) parse3(v, g_fogcol);
        else if (!strcmp(o, "-exposure")) g_exposure = (float)atof(v);
        else if (!strcmp(o, "-gamma")) g_gamma = (float)atof(v);
        else if (!strcmp(o, "-fog")) { if (sscanf(v, "%f,%f", &g_fog_d0, &g_fog_max) != 2) die("-fog"); }
        else if (!strcmp(o, "-ao")) { if (sscanf(v, "%f,%f,%d", &g_ao_r, &g_ao_k, &g_ao_n) != 3) die("-ao"); }
        else die(o);
        ++i;
    }
    if (g_ao_n > 64) g_ao_n = 64;
    /* sun: the direction toward the sun, az clockwise from +X like the columns */
    {
        float a = az * (float)M_PI / 180, e = el * (float)M_PI / 180;
        g_sun_dir[0] = cosf(e) * cosf(a); g_sun_dir[1] = -cosf(e) * sinf(a); g_sun_dir[2] = sinf(e);
    }
    /* AO directions: a fixed spiral over the hemisphere (no noise, so a wall
     * shades the same at every node and its tiles keep deduplicating). */
    for (int k = 0; k < g_ao_n; ++k) {
        float z = 0.15f + 0.8f * (k + 0.5f) / g_ao_n, r = sqrtf(1 - z * z), a = k * 2.39996f;
        g_ao_dir[k] = V(r * cosf(a), r * sinf(a), z);
    }
    load_soup(argv[1]);
    g_idx = malloc(sizeof(int) * g_ntri);
    for (uint32_t i = 0; i < g_ntri; ++i) g_idx[i] = (int)i;
    g_bvh = calloc(2 * g_ntri + 1, sizeof *g_bvh);
    build(0, (int)g_ntri);
    link_right();
    FILE *nf = fopen(argv[2], "r");
    if (!nf) die("nodes");
    char name[128]; float x, y, z, cy;
    float f = W / (2 * (float)M_PI);
    float *img = malloc(sizeof(float) * 3 * W * H);
    while (fscanf(nf, "%127s %f %f %f %f", name, &x, &y, &z, &cy) == 5) {
        v3 o = V(x, y, z);
        #pragma omp parallel for schedule(dynamic, 4)
        for (int py = 0; py < H; ++py)
            for (int px = 0; px < W; ++px) {
                float acc[3] = {0, 0, 0};
                for (int sy = 0; sy < SS; ++sy)
                    for (int sx = 0; sx < SS; ++sx) {
                        float th = 2 * (float)M_PI * (px + (sx + 0.5f) / SS) / W;
                        float sl = (cy - (py + (sy + 0.5f) / SS)) / f;
                        v3 d = norm(V(cosf(th), -sinf(th), sl));
                        float c[3];
                        shade(o, d, c);
                        for (int k = 0; k < 3; ++k) acc[k] += c[k];
                    }
                for (int k = 0; k < 3; ++k) img[(py * W + px) * 3 + k] = acc[k] / (SS * SS);
            }
        char path[512];
        snprintf(path, sizeof path, "%s/%s.ppm", argv[3], name);
        FILE *of = fopen(path, "wb");
        if (!of) die("open output");
        fprintf(of, "P6\n%d %d\n255\n", W, H);
        for (int i = 0; i < W * H * 3; ++i) {
            float s = img[i] <= 0 ? 0 : img[i] >= 1 ? 1 : img[i];
            s = powf(s, g_gamma);          /* > 1: deeper shadows, highs kept */
            fputc((int)(s * 255 + 0.5f), of);
        }
        fclose(of);
        fprintf(stderr, "%s\n", path);
    }
    return 0;
}
