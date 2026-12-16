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
 *
 * Planar mode (-planar F -headings N): true perspective views for the
 * perspective free-roam cart (tools/meshbake). NODES lines are "id x y z";
 * each node gives N views, heading h looking along yaw 2*pi*h/N clockwise
 * from +X (the panorama's column convention), focal F px, horizon at H/2.
 * View v = id * N + h. With OUTDIR "-" every view goes to stdout as raw RGB
 * (W*H*3 bytes, node order then heading order); otherwise view-%07d.ppm.
 *   -w W -h H -ss N        panorama size (640 x 152), N x N supersamples
 *   -sun az,el,strength    degrees; az clockwise-from-+X like the columns
 *   -suncol r,g,b  -ambcol r,g,b  -fogcol r,g,b   (0..1)
 *   -fog d0,dmax  -ao radius,strength,count  -exposure k (lit surfaces only)
 *   -gamma g               tone curve on the output: > 1 deepens the darks
 *   -sunpow p              sun falloff pow(n.L, p): p < 1 lets a low sun
 *                          still light the floor it grazes
 *   -sunrange R            sun shadow rays stop at R (distant walls cast
 *                          nothing: a low sun can still reach a window)
 *   -skymat i,j,...        materials drawn as sky (and open to shadow rays)
 *   -sky FILE.ppm          skybox image; -skyv v0,span_deg -skyyaw deg -skyk k
 *   -sunsize deg,glow      sun disc and glow drawn in the sky
 *   -sunsoft deg,N         soft sun shadows: N rays over a disc of radius deg
 *                          (the light cache only), a penumbra on lit floors
 *   -sunpath ...           GPU tracer only (ignored here)
 *   -fogsky 1              fog toward the skybox colour along the ray
 *   -linfog d0,d1,max      linear haze toward -linfogcol: 0 at d0, max at d1
 *   -sat s                 saturation of lit surfaces (1 = as is)
 *   -mip BIAS              mipmapped textures (footprint-matched level)
 *   -shaft X0,Y0,X1,Y1,Z0,Z1,STEP,K  a grid of where sunlight comes in under a
 *                          roof (sun visible, something solid straight up),
 *                          for the GPU tracer's light shafts (-shaftdump
 *                          FILE writes it, then stops; K is the GPU's)
 *   -suncore R,G,B -bloom K,P,R,G,B -suntint K,P   GPU tracer only (ignored here)
 *   -fill -hfog -grade -headlight -edge         GPU tracer only (ignored here)
 *   -lcache TEXEL          precompute light per triangle on a TEXEL grid
 *   -lcfocus x,y,r         ... TEXEL out to r from (x, y), growing with
 *                          distance beyond (far light coarser)
 *   -camlight near,lo,bands  static light diminishes with eye distance:
 *                          1 to near, then near/t, floor lo, in bands steps
 *   -matsun i:k,...        sun gain per material (a dark carpet that should glow)
 *   -matsat i:s,...        saturation per material (overrides -sat)
 *   -tone lift,shoulder    lift the darks (toe), roll off highs above shoulder
 *   -lcdump FILE           write the light cache (for the GPU tracer) and exit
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

typedef struct { float ambient; uint32_t fullbright, w, h; uint8_t *rgb;
                 int nmip; uint32_t mw[16], mh[16]; float *mip[16]; int sky;
                 float sunk, sat; } mat_t;   /* -matsun, -matsat (sat < 0: -sat) */
typedef struct { v3 p[3]; float uv[6]; uint32_t m; v3 n; float dens; } tri_t;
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
                if (any_hit && g_mat[t->m].sky) continue;   /* sky is open */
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
static float g_sun_dir[3], g_sun_k = 1.2f, g_sun_pow = 1.0f, g_sun_range = 1e9f;
static float g_sunsoft_r = 0; static int g_sunsoft_n = 0;   /* -sunsoft: tan of the disc radius, rays */
static float g_suncol[3] = {1.0f, 0.86f, 0.66f}, g_ambcol[3] = {0.92f, 0.95f, 1.0f};
static float g_fogcol[3] = {0.07f, 0.065f, 0.06f};
static float g_fog_d0 = 160, g_fog_max = 1400, g_exposure = 1.0f, g_gamma = 1.0f;
static float g_ao_r = 40, g_ao_k = 0.55f; static int g_ao_n = 12;
static v3 g_ao_dir[64];

/* Skybox (-sky FILE.ppm): an equirectangular-style image, column u = yaw
 * clockwise from +X / 2pi (+ -skyyaw), row v = v0 - elevation / span
 * (-skyv v0,span_deg; rows past the edges clamp). Plus the sun: a disc of
 * -sunsize degrees and a two-lobe glow, drawn wherever sky is seen. */
static uint8_t *g_sky; static int g_skyw, g_skyh;
static float g_sky_v0 = 0.5f, g_sky_span = 180, g_sky_yaw = 0, g_sky_k = 1.0f;
static float g_sun_size = 1.6f, g_sun_glow = 0.6f;
static int g_fog_sky = 0;
static float g_sat = 1, g_lf0 = 0, g_lf1 = 0, g_lfmax = 0, g_lfcol[3] = {0.62f, 0.50f, 0.38f};
/* -camlight near,lo,bands: the static light diminishes with distance from
 * the eye, Doom-style: full (1) out to near, then near/t, never below lo,
 * stepped into bands levels between lo and 1 (0 = smooth). Sun untouched. */
static float g_cl_near = 0, g_cl_lo = 1; static int g_cl_bands = 0;
/* -tone lift,shoulder: lift raises the darks (x + lift*(1-x)^4 ... folded
 * into a toe), shoulder rolls the highs off softly from that level up. */
static float g_lift = 0, g_shoulder = 1;
static float camlight(float t) {
    if (g_cl_near <= 0 || t <= g_cl_near) return 1;
    float g = g_cl_near / t;
    if (g < g_cl_lo) g = g_cl_lo;
    if (g_cl_bands > 0 && g_cl_lo < 1) {
        float x = (g - g_cl_lo) / (1 - g_cl_lo);
        x = ceilf(x * g_cl_bands - 1e-4f) / g_cl_bands;
        g = g_cl_lo + (1 - g_cl_lo) * x;
    }
    return g;
}
/* Linear light in (unclamped), display value out: shoulder (highs above it
 * roll off toward 1 instead of clipping), clamp, -gamma, then the toe lift. */
static float tone(float s) {
    if (s < 0) s = 0;
    if (g_shoulder < 1 && s > g_shoulder) {
        float r = 1 - g_shoulder;
        s = g_shoulder + r * (1 - expf(-(s - g_shoulder) / r));
    }
    if (s > 1) s = 1;
    s = powf(s, g_gamma);
    if (g_lift > 0) s += g_lift * s * (1 - s) * (1 - s) * 4;   /* ends fixed */
    return s > 1 ? 1 : s;
}
static void sky_img(v3 d, float *c) {
    float az = atan2f(-d.y, d.x); if (az < 0) az += 2 * (float)M_PI;
    float el = asinf(d.z < -1 ? -1 : d.z > 1 ? 1 : d.z) * 180 / (float)M_PI;
    float u = az / (2 * (float)M_PI) + g_sky_yaw / 360, v = g_sky_v0 - el / g_sky_span;
    u -= floorf(u);
    int x = (int)(u * g_skyw) % g_skyw, y = (int)(v * g_skyh);
    if (y < 0) y = 0; if (y >= g_skyh) y = g_skyh - 1;
    const uint8_t *px = &g_sky[((size_t)y * g_skyw + x) * 3];
    for (int k = 0; k < 3; ++k) c[k] = px[k] / 255.0f * g_sky_k;
}
static void sky(v3 d, float *c) {
    if (g_sky) {
        sky_img(d, c);
        v3 s = V(g_sun_dir[0], g_sun_dir[1], g_sun_dir[2]);
        float g = dot(d, s), cs = cosf(g_sun_size * (float)M_PI / 180);
        if (g >= cs) { c[0] = c[1] = c[2] = 1.6f; return; }
        float glow = g > 0 ? g_sun_glow * (powf(g, 600.0f) + 0.35f * powf(g, 40.0f)) : 0;
        for (int k = 0; k < 3; ++k) c[k] += glow * g_suncol[k];
        return;
    }
    float e = d.z > 0 ? d.z : 0;
    float hz[3] = {0.80f, 0.84f, 0.90f}, zn[3] = {0.36f, 0.52f, 0.82f};
    v3 s = V(g_sun_dir[0], g_sun_dir[1], g_sun_dir[2]);
    float g = dot(d, s); g = g > 0 ? powf(g, 64.0f) : 0;
    for (int k = 0; k < 3; ++k) c[k] = hz[k] + (zn[k] - hz[k]) * sqrtf(e) + g * 0.5f;
}

/* Light at point p on triangle t, facing n, as two scalars: L[0] = ambient
 * * AO (the static world light), L[1] = sun * shadow. shade() colours them
 * (-ambcol, -suncol) and scales the first by the camera-distance light. */
static void light_at(const tri_t *t, v3 p, v3 n, float *L) {
    const mat_t *m = &g_mat[t->m];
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
    if (ndl > 0) {
        hit_t hh;
        if (g_sunsoft_n > 1) {   /* the sun's disc: the lit share of N rays over it, a penumbra */
            v3 a = fabsf(s.z) < 0.9f ? V(0, 0, 1) : V(1, 0, 0);
            v3 sx = norm(cross(a, s)), sy = cross(s, sx);
            int lit = 0;
            for (int k = 0; k < g_sunsoft_n; ++k) {
                /* golden-angle spiral over the disc, the same for every point */
                float r = g_sunsoft_r * sqrtf((k + 0.5f) / g_sunsoft_n), th = 2.39996323f * k;
                v3 d = norm(add(s, add(mul(sx, r * cosf(th)), mul(sy, r * sinf(th)))));
                lit += !trace(po, d, g_sun_range, &hh, 1);
            }
            sun = powf(ndl, g_sun_pow) * g_sun_k * (float)lit / g_sunsoft_n;
        } else sun = trace(po, s, g_sun_range, &hh, 1) ? 0 : powf(ndl, g_sun_pow) * g_sun_k;
    }
    L[0] = m->ambient * ao; L[1] = sun;
}

/* Light cache (-lcache TEXEL): each lit triangle carries an (n+1)^2 grid of
 * light samples over its barycentric (u, v), n = longest edge / TEXEL, both
 * faces (a wall can be seen from either side), computed once up front; a
 * pixel then costs its primary ray only and reads the light bilinearly.
 * Grid points past the triangle's u + v = 1 edge are folded back onto it, so
 * no sample sits inside a neighbouring wall. */
static float g_lc_texel = 0, g_lc_cx = 0, g_lc_cy = 0, g_lc_r = 1e30f;
static float **g_lc;          /* per triangle: 2 faces x (n+1)^2 x 3 */
static int *g_lc_n;
static void lcache_build(void) {
    g_lc = calloc(g_ntri, sizeof *g_lc);
    g_lc_n = calloc(g_ntri, sizeof *g_lc_n);
    long total = 0;
    for (uint32_t i = 0; i < g_ntri; ++i) {
        tri_t *t = &g_tri[i];
        if (g_mat[t->m].fullbright) continue;
        float e = sqrtf(fmaxf(dot(sub(t->p[1], t->p[0]), sub(t->p[1], t->p[0])),
                        fmaxf(dot(sub(t->p[2], t->p[0]), sub(t->p[2], t->p[0])),
                              dot(sub(t->p[2], t->p[1]), sub(t->p[2], t->p[1])))));
        /* texel grows with distance past -lcfocus's radius: far surfaces
         * cover few pixels, so their light can be coarse */
        float dx = fmaxf(fminf(t->p[0].x, fminf(t->p[1].x, t->p[2].x)) - g_lc_cx,
                         g_lc_cx - fmaxf(t->p[0].x, fmaxf(t->p[1].x, t->p[2].x)));
        float dy = fmaxf(fminf(t->p[0].y, fminf(t->p[1].y, t->p[2].y)) - g_lc_cy,
                         g_lc_cy - fmaxf(t->p[0].y, fmaxf(t->p[1].y, t->p[2].y)));
        float dist = sqrtf(fmaxf(dx, 0) * fmaxf(dx, 0) + fmaxf(dy, 0) * fmaxf(dy, 0));
        float tex = g_lc_texel * (dist > g_lc_r ? dist / g_lc_r : 1);
        int n = (int)ceilf(e / tex);
        if (n < 1) n = 1;
        if (n > 1024) n = 1024;
        g_lc_n[i] = n;
        g_lc[i] = malloc(sizeof(float) * 2 * (n + 1) * (n + 1) * 2);
        total += 2L * (n + 1) * (n + 1);
    }
        int i;
        #pragma omp parallel for schedule(dynamic, 1)
        for (i = 0; i < (int)g_ntri; ++i) {
        if (!g_lc[i]) continue;
        tri_t *t = &g_tri[i];
        int n = g_lc_n[i];
        for (int f = 0; f < 2; ++f) {
            v3 nn = f ? mul(t->n, -1) : t->n;
            for (int b = 0; b <= n; ++b)
                for (int a = 0; a <= n; ++a) {
                    float u = (float)a / n, v = (float)b / n;
                    if (u + v > 1) { float k = 1 / (u + v); u *= k; v *= k; }
                    v3 p = add(t->p[0], add(mul(sub(t->p[1], t->p[0]), u), mul(sub(t->p[2], t->p[0]), v)));
                    light_at(t, p, nn, &g_lc[i][((f * (n + 1) + b) * (n + 1) + a) * 2]);
                }
        }
    }
    fprintf(stderr, "light cache: %ld samples\n", total);
}
static void lcache_get(int ti, int face, float u, float v, float *L) {
    int n = g_lc_n[ti];
    float fu = u * n, fv = v * n;
    int a = (int)floorf(fu), b = (int)floorf(fv);
    if (a < 0) a = 0; if (a > n - 1) a = n - 1;
    if (b < 0) b = 0; if (b > n - 1) b = n - 1;
    float wu = fu - a, wv = fv - b;
    wu = wu < 0 ? 0 : wu > 1 ? 1 : wu; wv = wv < 0 ? 0 : wv > 1 ? 1 : wv;
    const float *g = &g_lc[ti][(size_t)face * (n + 1) * (n + 1) * 2];
    const float *p00 = &g[((b) * (n + 1) + a) * 2], *p10 = &g[((b) * (n + 1) + a + 1) * 2];
    const float *p01 = &g[((b + 1) * (n + 1) + a) * 2], *p11 = &g[((b + 1) * (n + 1) + a + 1) * 2];
    for (int k = 0; k < 2; ++k)
        L[k] = (p00[k] * (1 - wu) + p10[k] * wu) * (1 - wv) + (p01[k] * (1 - wu) + p11[k] * wu) * wv;
}

/* Mipmaps (-mip BIAS): each texture's box-filtered chain; a hit reads the
 * level whose texel matches the pixel's footprint there, log2(t * pixel
 * angle * texels per world unit / max(|cos|, 0.3) / SS) + BIAS, nearest
 * texel (Doom-crisp up close, averaged far away: far walls and floors stop
 * shimmering into noise the tile set cannot hold). */
static int g_mip = 0, g_ss = 1;
static float g_mip_bias = 0, g_pix_angle = 1.0f / 80;
static void build_mips(void) {
    for (uint32_t i = 0; i < g_nmat; ++i) {
        mat_t *m = &g_mat[i];
        uint32_t w = m->w, h = m->h;
        m->mip[0] = malloc(sizeof(float) * 3 * w * h);
        for (size_t k = 0; k < (size_t)w * h * 3; ++k) m->mip[0][k] = m->rgb[k] / 255.0f;
        m->mw[0] = w; m->mh[0] = h; m->nmip = 1;
        while ((w > 1 || h > 1) && m->nmip < 16) {
            uint32_t nw = w > 1 ? w / 2 : 1, nh = h > 1 ? h / 2 : 1;
            float *src = m->mip[m->nmip - 1], *dst = malloc(sizeof(float) * 3 * nw * nh);
            for (uint32_t y = 0; y < nh; ++y)
                for (uint32_t x = 0; x < nw; ++x)
                    for (int k = 0; k < 3; ++k) {
                        float a = 0; int n = 0;
                        for (uint32_t yy = y * 2; yy < y * 2 + 2 && yy < h; ++yy)
                            for (uint32_t xx = x * 2; xx < x * 2 + 2 && xx < w; ++xx) { a += src[(yy * w + xx) * 3 + k]; ++n; }
                        dst[(y * nw + x) * 3 + k] = a / n;
                    }
            m->mip[m->nmip] = dst; m->mw[m->nmip] = nw; m->mh[m->nmip] = nh; ++m->nmip;
            w = nw; h = nh;
        }
    }
    for (uint32_t i = 0; i < g_ntri; ++i) {
        tri_t *t = &g_tri[i]; mat_t *m = &g_mat[t->m];
        float wa = sqrtf(dot(cross(sub(t->p[1], t->p[0]), sub(t->p[2], t->p[0])), cross(sub(t->p[1], t->p[0]), sub(t->p[2], t->p[0]))));
        float du1 = (t->uv[2] - t->uv[0]) * m->w, dv1 = (t->uv[3] - t->uv[1]) * m->h;
        float du2 = (t->uv[4] - t->uv[0]) * m->w, dv2 = (t->uv[5] - t->uv[1]) * m->h;
        float ta = fabsf(du1 * dv2 - du2 * dv1);
        t->dens = wa > 1e-9f ? sqrtf(ta / wa) : 1;
    }
}

static void shade(v3 o, v3 d, float *c) {
    hit_t h;
    if (!trace(o, d, 1e9f, &h, 0)) { sky(d, c); return; }
    tri_t *t = &g_tri[h.tri];
    mat_t *m = &g_mat[t->m];
    if (m->sky) { sky(d, c); return; }
    float fogc[3];
    if (g_fog_sky && g_sky) sky_img(d, fogc); else memcpy(fogc, g_fogcol, sizeof fogc);
    if (h.t >= g_fog_max) { memcpy(c, fogc, sizeof fogc); return; }
    float w0 = 1 - h.u - h.v;
    float u = w0 * t->uv[0] + h.u * t->uv[2] + h.v * t->uv[4];
    float v = w0 * t->uv[1] + h.u * t->uv[3] + h.v * t->uv[5];
    int tx = (int)floorf(u * m->w), ty = (int)floorf(v * m->h);
    tx %= (int)m->w; if (tx < 0) tx += m->w;
    ty %= (int)m->h; if (ty < 0) ty += m->h;
    float px[3];
    if (g_mip) {
        float cosv = fabsf(dot(t->n, d)); if (cosv < 0.3f) cosv = 0.3f;
        float fp = h.t * g_pix_angle * t->dens / cosv / g_ss;
        int lv = fp > 1 ? (int)floorf(log2f(fp) + g_mip_bias + 0.5f) : 0;
        if (lv < 0) lv = 0; if (lv >= m->nmip) lv = m->nmip - 1;
        int mw = (int)m->mw[lv], mh = (int)m->mh[lv];
        int x2 = (int)floorf(u * mw) % mw, y2 = (int)floorf(v * mh) % mh;
        if (x2 < 0) x2 += mw; if (y2 < 0) y2 += mh;
        for (int k = 0; k < 3; ++k) px[k] = m->mip[lv][((size_t)y2 * mw + x2) * 3 + k] * 255;
    } else {
        for (int k = 0; k < 3; ++k) px[k] = m->rgb[((size_t)ty * m->w + tx) * 3 + k];
    }
    float L[3] = {1, 1, 1};
    if (!m->fullbright) {
        v3 n = t->n;
        int face = 0;
        float as[2];
        if (dot(n, d) > 0) { n = mul(n, -1); face = 1; }
        if (g_lc) lcache_get(h.tri, face, h.u, h.v, as);
        else light_at(t, add(o, mul(d, h.t)), n, as);
        float a = as[0] * camlight(h.t);
        for (int k = 0; k < 3; ++k) L[k] = a * g_ambcol[k] + as[1] * m->sunk * g_suncol[k];
    }
    float f = logf(1 + h.t / g_fog_d0) / logf(1 + g_fog_max / g_fog_d0);
    if (f > 1) f = 1;
    for (int k = 0; k < 3; ++k) {
        float x = px[k] / 255.0f * L[k] * g_exposure;
        if (x > 1 && g_shoulder >= 1) x = 1;   /* -tone rolls highs off later */
        c[k] = x + (fogc[k] - x) * f;
    }
    if (g_lfmax > 0) {   /* linear haze: tints with distance, never hides */
        float lf = (h.t - g_lf0) / (g_lf1 - g_lf0);
        lf = (lf < 0 ? 0 : lf > 1 ? 1 : lf) * g_lfmax;
        for (int k = 0; k < 3; ++k) c[k] += (g_lfcol[k] - c[k]) * lf;
    }
    float sat = m->sat >= 0 ? m->sat : g_sat;
    if (sat != 1) {
        float y = 0.299f * c[0] + 0.587f * c[1] + 0.114f * c[2];
        for (int k = 0; k < 3; ++k) c[k] = y + (c[k] - y) * sat;
    }
}

static void parse3(const char *s, float *o) { if (sscanf(s, "%f,%f,%f", &o[0], &o[1], &o[2]) != 3) die("bad triple"); }

int main(int argc, char **argv) {
    if (argc < 4) die("usage: pano_trace SOUP NODES OUTDIR [options]");
    int W = 640, H = 152, SS = 2, headings = 0;
    const char *skymats = NULL, *skyfile = NULL, *matsun = NULL, *matsat = NULL, *lcdump = NULL;
    const char *shaftdump = NULL;
    float sh[8] = {0};
    float planar = 0;
    float az = -20, el = 24;
    for (int i = 4; i < argc; ++i) {
        const char *o = argv[i], *v = i + 1 < argc ? argv[i + 1] : "";
        if (!strcmp(o, "-w")) W = atoi(v);
        else if (!strcmp(o, "-h")) H = atoi(v);
        else if (!strcmp(o, "-ss")) SS = atoi(v);
        else if (!strcmp(o, "-planar")) planar = (float)atof(v);
        else if (!strcmp(o, "-sunpow")) g_sun_pow = (float)atof(v);
        else if (!strcmp(o, "-skymat")) skymats = v;
        else if (!strcmp(o, "-matsun")) matsun = v;
        else if (!strcmp(o, "-matsat")) matsat = v;
        else if (!strcmp(o, "-sky")) skyfile = v;
        else if (!strcmp(o, "-skyv")) { if (sscanf(v, "%f,%f", &g_sky_v0, &g_sky_span) != 2) die("-skyv"); }
        else if (!strcmp(o, "-skyyaw")) g_sky_yaw = (float)atof(v);
        else if (!strcmp(o, "-skyk")) g_sky_k = (float)atof(v);
        else if (!strcmp(o, "-sunsoft")) { float dg; if (sscanf(v, "%f,%d", &dg, &g_sunsoft_n) != 2) die("-sunsoft");
                                            g_sunsoft_r = tanf(dg * 3.14159265f / 180); }
        else if (!strcmp(o, "-sunpath") || !strcmp(o, "-shaftphase") || !strcmp(o, "-pshadow") || !strcmp(o, "-poison") || !strcmp(o, "-lamp") || !strcmp(o, "-mirror")) {}
        else if (!strcmp(o, "-sunsize")) { if (sscanf(v, "%f,%f", &g_sun_size, &g_sun_glow) != 2) die("-sunsize"); }
        else if (!strcmp(o, "-sat")) g_sat = (float)atof(v);
        else if (!strcmp(o, "-camlight")) { if (sscanf(v, "%f,%f,%d", &g_cl_near, &g_cl_lo, &g_cl_bands) != 3) die("-camlight"); }
        else if (!strcmp(o, "-tone")) { if (sscanf(v, "%f,%f", &g_lift, &g_shoulder) != 2) die("-tone"); }
        else if (!strcmp(o, "-linfog")) { if (sscanf(v, "%f,%f,%f", &g_lf0, &g_lf1, &g_lfmax) != 3) die("-linfog"); }
        else if (!strcmp(o, "-linfogcol")) parse3(v, g_lfcol);
        else if (!strcmp(o, "-fogsky")) { g_fog_sky = atoi(v); }
        else if (!strcmp(o, "-mip")) { g_mip = 1; g_mip_bias = (float)atof(v); }
        else if (!strcmp(o, "-sunrange")) g_sun_range = (float)atof(v);
        else if (!strcmp(o, "-lcache")) g_lc_texel = (float)atof(v);
        else if (!strcmp(o, "-lcdump")) lcdump = v;
        else if (!strcmp(o, "-shaftdump")) shaftdump = v;
        else if (!strcmp(o, "-shaft")) { if (sscanf(v, "%f,%f,%f,%f,%f,%f,%f,%f", sh, sh + 1, sh + 2, sh + 3,
                                                    sh + 4, sh + 5, sh + 6, sh + 7) < 7) die("-shaft"); }
        else if (!strcmp(o, "-suncore") || !strcmp(o, "-bloom") || !strcmp(o, "-suntint")
                 || !strcmp(o, "-fill") || !strcmp(o, "-hfog") || !strcmp(o, "-grade")
                 || !strcmp(o, "-headlight") || !strcmp(o, "-edge") || !strcmp(o, "-texk")) {}
        else if (!strcmp(o, "-lcfocus")) { if (sscanf(v, "%f,%f,%f", &g_lc_cx, &g_lc_cy, &g_lc_r) != 3) die("-lcfocus"); }
        else if (!strcmp(o, "-headings")) headings = atoi(v);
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
    for (uint32_t k = 0; k < g_nmat; ++k) { g_mat[k].sunk = 1; g_mat[k].sat = -1; }
    for (int w = 0; w < 2; ++w) {   /* "i:k,j:k": per-material sun gain / saturation */
        const char *q = w ? matsat : matsun;
        while (q && *q) {
            int k; float f;
            if (sscanf(q, "%d:%f", &k, &f) != 2 || k < 0 || k >= (int)g_nmat) die("-matsun/-matsat i:k,...");
            if (w) g_mat[k].sat = f; else g_mat[k].sunk = f;
            while (*q && *q != ',') ++q; if (*q) ++q;
        }
    }
    if (skymats) {   /* comma-separated material indices drawn as sky */
        const char *q = skymats;
        while (*q) { int k = atoi(q); if (k >= 0 && k < (int)g_nmat) g_mat[k].sky = 1;
                     while (*q && *q != ',') ++q; if (*q) ++q; }
    }
    if (skyfile) {
        FILE *sf = fopen(skyfile, "rb"); int mx;
        if (!sf || fscanf(sf, "P6 %d %d %d", &g_skyw, &g_skyh, &mx) != 3) die("-sky: want a binary PPM");
        fgetc(sf);
        g_sky = malloc((size_t)g_skyw * g_skyh * 3);
        if (fread(g_sky, 3, (size_t)g_skyw * g_skyh, sf) != (size_t)g_skyw * g_skyh) die("-sky: short");
        fclose(sf);
    }
    g_ss = SS;
    g_pix_angle = planar > 0 ? 1.0f / planar : 2 * (float)M_PI / W;
    if (g_mip) build_mips();
    g_idx = malloc(sizeof(int) * g_ntri);
    for (uint32_t i = 0; i < g_ntri; ++i) g_idx[i] = (int)i;
    g_bvh = calloc(2 * g_ntri + 1, sizeof *g_bvh);
    build(0, (int)g_ntri);
    link_right();
    if (shaftdump) {   /* "SHAFT1\0\0", f32 x0 y0 z0 step, i32 nx ny nz, u8 [nz][ny][nx]:
                        * 1 where the sun reaches and a roof is overhead */
        if (sh[6] <= 0) die("-shaftdump needs -shaft");
        float st = sh[6];
        int nx = (int)((sh[2] - sh[0]) / st) + 1, ny = (int)((sh[3] - sh[1]) / st) + 1, nz = (int)((sh[5] - sh[4]) / st) + 1;
        uint8_t *g = calloc((size_t)nx * ny * nz, 1);
        v3 s = V(g_sun_dir[0], g_sun_dir[1], g_sun_dir[2]), up = V(0, 0, 1);
        long lit = 0;
        #pragma omp parallel for schedule(dynamic, 1) reduction(+:lit)
        for (int z = 0; z < nz; ++z)
            for (int y = 0; y < ny; ++y)
                for (int x = 0; x < nx; ++x) {
                    v3 p = V(sh[0] + x * st, sh[1] + y * st, sh[4] + z * st);
                    hit_t hh;
                    if (!trace(p, up, 4000, &hh, 1)) continue;          /* open sky: no shaft */
                    if (trace(p, s, g_sun_range, &hh, 1)) continue;      /* in shadow */
                    g[((size_t)z * ny + y) * nx + x] = 1; ++lit;
                }
        FILE *df = fopen(shaftdump, "wb");
        if (!df) die("-shaftdump: open");
        fwrite("SHAFT1\0\0", 1, 8, df);
        float h4[4] = {sh[0], sh[1], sh[4], st}; int32_t n3[3] = {nx, ny, nz};
        fwrite(h4, 4, 4, df); fwrite(n3, 4, 3, df); fwrite(g, 1, (size_t)nx * ny * nz, df);
        fclose(df);
        fprintf(stderr, "shaft grid %dx%dx%d, %ld lit\n", nx, ny, nz, lit);
        return 0;
    }
    if (g_lc_texel > 0) lcache_build();
    if (lcdump) {   /* the light cache for the GPU tracer (meshbake/torch_trace.py), then stop:
                     * "LCACHE1\0", u32 ntri, i32 n[ntri] (0: none), then per
                     * triangle with n > 0: 2 faces x (n+1)^2 x {ambient*AO, sun} f32 */
        if (!g_lc) die("-lcdump needs -lcache");
        FILE *df = fopen(lcdump, "wb");
        if (!df) die("-lcdump: open");
        fwrite("LCACHE1\0", 1, 8, df);
        fwrite(&g_ntri, 4, 1, df);
        for (uint32_t i = 0; i < g_ntri; ++i) { int32_t n = g_lc[i] ? g_lc_n[i] : 0; fwrite(&n, 4, 1, df); }
        for (uint32_t i = 0; i < g_ntri; ++i)
            if (g_lc[i]) fwrite(g_lc[i], sizeof(float), (size_t)2 * (g_lc_n[i] + 1) * (g_lc_n[i] + 1) * 2, df);
        fclose(df);
        return 0;
    }
    FILE *nf = fopen(argv[2], "r");
    if (!nf) die("nodes");
    if (planar > 0) {
        int stream = !strcmp(argv[3], "-"), id;
        float x, y, z;
        uint8_t *out = malloc((size_t)W * H * 3);
        if (headings < 1) headings = 1;
        while (fscanf(nf, "%d %f %f %f", &id, &x, &y, &z) == 4) {
            v3 o = V(x, y, z);
            for (int hd = 0; hd < headings; ++hd) {
                float th = 2 * (float)M_PI * hd / headings;
                v3 fw = V(cosf(th), -sinf(th), 0), rt = V(-sinf(th), -cosf(th), 0), up = V(0, 0, 1);
                #pragma omp parallel for schedule(dynamic, 2)
                for (int py = 0; py < H; ++py)
                    for (int px = 0; px < W; ++px) {
                        float acc[3] = {0, 0, 0};
                        for (int sy = 0; sy < SS; ++sy)
                            for (int sx = 0; sx < SS; ++sx) {
                                float a = (px + (sx + 0.5f) / SS - W * 0.5f) / planar;
                                float b = (H * 0.5f - (py + (sy + 0.5f) / SS)) / planar;
                                v3 d = norm(add(fw, add(mul(rt, a), mul(up, b))));
                                float c[3];
                                shade(o, d, c);
                                for (int k = 0; k < 3; ++k) acc[k] += c[k];
                            }
                        for (int k = 0; k < 3; ++k) {
                            out[(py * W + px) * 3 + k] = (uint8_t)(tone(acc[k] / (SS * SS)) * 255 + 0.5f);
                        }
                    }
                if (stream) {
                    if (fwrite(out, 1, (size_t)W * H * 3, stdout) != (size_t)W * H * 3) die("stdout");
                } else {
                    char path[512];
                    snprintf(path, sizeof path, "%s/view-%07d.ppm", argv[3], id * headings + hd);
                    FILE *of = fopen(path, "wb");
                    if (!of) die("open output");
                    fprintf(of, "P6\n%d %d\n255\n", W, H);
                    fwrite(out, 1, (size_t)W * H * 3, of);
                    fclose(of);
                }
            }
            if (stream) fflush(stdout);
        }
        return 0;
    }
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
            float s = tone(img[i]);        /* gamma > 1: deeper shadows */
            fputc((int)(s * 255 + 0.5f), of);
        }
        fclose(of);
        fprintf(stderr, "%s\n", path);
    }
    return 0;
}
