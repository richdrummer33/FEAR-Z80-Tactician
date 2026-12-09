/*
 * Headless libretro front end: load a ROM, run it, save what it displays.
 *
 * Every ROM in this repository is compiled and then analysed statically, and
 * none is ever executed, so a build that displays an empty or wrongly
 * coloured screen still passes. This is the smallest thing that closes that:
 * it drives a libretro core with no window, no audio and no input, runs a
 * fixed number of frames, and writes the final frame as a PPM.
 *
 * The libretro structs below are declared here rather than vendored from a
 * core's source tree, so this file depends on the ABI and not on a particular
 * emulator's checkout. They must match the public API exactly; only the parts
 * this front end touches are declared.
 *
 * Usage: libretro_shot CORE.so ROM FRAMES OUT.ppm
 */
#include <dlfcn.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

enum { PIXFMT_0RGB1555 = 0, PIXFMT_XRGB8888 = 1, PIXFMT_RGB565 = 2 };
#define ENV_SET_PIXEL_FORMAT 10

struct retro_game_info {
    const char *path; const void *data; size_t size; const char *meta;
};
struct retro_game_geometry {
    unsigned base_width, base_height, max_width, max_height;
    float aspect_ratio;
};
struct retro_system_timing { double fps, sample_rate; };
struct retro_system_av_info {
    struct retro_game_geometry geometry; struct retro_system_timing timing;
};

static unsigned g_fmt = PIXFMT_0RGB1555;
static unsigned g_w, g_h;
static uint8_t *g_rgb;

static int env_cb(unsigned cmd, void *data){
    if(cmd == ENV_SET_PIXEL_FORMAT){ g_fmt = *(const unsigned *)data; return 1; }
    /* Everything else is declined. A core must cope with a front end that
     * offers nothing, and declining keeps this honest about what is emulated:
     * no save directory, no rumble, no frame-time callback. */
    return 0;
}

static void video_cb(const void *data, unsigned w, unsigned h, size_t pitch){
    unsigned x, y;
    if(!data) return;              /* duped frame: keep the previous capture */
    free(g_rgb);
    g_rgb = (uint8_t *)malloc((size_t)w * h * 3u);
    if(!g_rgb){ g_w = g_h = 0u; return; }
    g_w = w; g_h = h;
    for(y = 0u; y < h; ++y){
        const uint8_t *row = (const uint8_t *)data + (size_t)y * pitch;
        for(x = 0u; x < w; ++x){
            uint8_t r, g, b;
            if(g_fmt == PIXFMT_XRGB8888){
                uint32_t p = ((const uint32_t *)row)[x];
                r = (uint8_t)(p >> 16); g = (uint8_t)(p >> 8); b = (uint8_t)p;
            }else{
                uint16_t p = ((const uint16_t *)row)[x];
                if(g_fmt == PIXFMT_RGB565){
                    r = (uint8_t)((p >> 11) & 0x1fu); r = (uint8_t)((r * 255u) / 31u);
                    g = (uint8_t)((p >> 5) & 0x3fu);  g = (uint8_t)((g * 255u) / 63u);
                    b = (uint8_t)(p & 0x1fu);         b = (uint8_t)((b * 255u) / 31u);
                }else{
                    r = (uint8_t)((p >> 10) & 0x1fu); r = (uint8_t)((r * 255u) / 31u);
                    g = (uint8_t)((p >> 5) & 0x1fu);  g = (uint8_t)((g * 255u) / 31u);
                    b = (uint8_t)(p & 0x1fu);         b = (uint8_t)((b * 255u) / 31u);
                }
            }
            g_rgb[((size_t)y * w + x) * 3u + 0u] = r;
            g_rgb[((size_t)y * w + x) * 3u + 1u] = g;
            g_rgb[((size_t)y * w + x) * 3u + 2u] = b;
        }
    }
}

static void audio_cb(int16_t l, int16_t r){ (void)l; (void)r; }
static size_t audio_batch_cb(const int16_t *d, size_t f){ (void)d; return f; }
/* TT_INPUT="first-last:BUTTONS,..." holds buttons over frame ranges (1-based,
 * inclusive). BUTTONS: any of L R U D A B S (start), e.g. "100-400:R,500-560:L". */
static unsigned g_frame;
static void input_poll_cb(void){}
static int16_t input_state_cb(unsigned port, unsigned dev, unsigned idx, unsigned id){
    const char *in = getenv("TT_INPUT");
    (void)idx;
    if(port || dev != 1u || !in) return 0;      /* RETRO_DEVICE_JOYPAD */
    while(*in){
        unsigned a = 0u, b = 0u; char btn[16] = {0}; int n = 0;
        if(sscanf(in, "%u-%u:%15[LRUDABS]%n", &a, &b, btn, &n) < 3) break;
        if(g_frame >= a && g_frame <= b){
            const char *c;
            for(c = btn; *c; ++c){
                unsigned want = *c=='B'?0u:*c=='S'?3u:*c=='U'?4u:*c=='D'?5u:
                                *c=='L'?6u:*c=='R'?7u:*c=='A'?8u:99u;
                if(want == id) return 1;
            }
        }
        in += n;
        if(*in == ',') ++in;
    }
    return 0;
}

#define SYM(var, name, type) \
    do{ *(void **)(&var) = dlsym(core, name); \
        if(!var){ fprintf(stderr, "missing %s\n", name); return 2; } }while(0); \
    (void)sizeof(type)

int main(int argc, char **argv){
    void *core; FILE *f; long size; void *rom; unsigned i, frames;
    void (*p_set_env)(int (*)(unsigned, void *));
    void (*p_set_video)(void (*)(const void *, unsigned, unsigned, size_t));
    void (*p_set_audio)(void (*)(int16_t, int16_t));
    void (*p_set_audio_batch)(size_t (*)(const int16_t *, size_t));
    void (*p_set_input_poll)(void (*)(void));
    void (*p_set_input_state)(int16_t (*)(unsigned, unsigned, unsigned, unsigned));
    void (*p_init)(void);
    void (*p_deinit)(void);
    int (*p_load)(const struct retro_game_info *);
    void (*p_run)(void);
static void *(*p_get_mem)(unsigned);
static size_t (*p_get_mem_size)(unsigned);
    void (*p_unload)(void);

    if(argc < 5){
        fprintf(stderr, "usage: %s CORE.so ROM FRAMES OUT.ppm\n", argv[0]);
        return 2;
    }
    frames = (unsigned)strtoul(argv[3], NULL, 10);

    core = dlopen(argv[1], RTLD_NOW);
    if(!core){ fprintf(stderr, "dlopen: %s\n", dlerror()); return 2; }

    SYM(p_set_env, "retro_set_environment", int);
    SYM(p_set_video, "retro_set_video_refresh", int);
    SYM(p_set_audio, "retro_set_audio_sample", int);
    SYM(p_set_audio_batch, "retro_set_audio_sample_batch", int);
    SYM(p_set_input_poll, "retro_set_input_poll", int);
    SYM(p_set_input_state, "retro_set_input_state", int);
    SYM(p_init, "retro_init", int);
    SYM(p_deinit, "retro_deinit", int);
    SYM(p_load, "retro_load_game", int);
    SYM(p_run, "retro_run", int);
    SYM(p_unload, "retro_unload_game", int);
    SYM(p_get_mem, "retro_get_memory_data", int);
    SYM(p_get_mem_size, "retro_get_memory_size", int);

    /* The environment callback must be in place before retro_init: a core is
     * entitled to query the front end while initialising. */
    p_set_env(env_cb);
    p_set_video(video_cb);
    p_set_audio(audio_cb);
    p_set_audio_batch(audio_batch_cb);
    p_set_input_poll(input_poll_cb);
    p_set_input_state(input_state_cb);
    p_init();

    f = fopen(argv[2], "rb");
    if(!f){ fprintf(stderr, "cannot open %s\n", argv[2]); return 2; }
    fseek(f, 0, SEEK_END); size = ftell(f); fseek(f, 0, SEEK_SET);
    rom = malloc((size_t)size);
    if(!rom || fread(rom, 1u, (size_t)size, f) != (size_t)size){
        fprintf(stderr, "cannot read %s\n", argv[2]); return 2;
    }
    fclose(f);

    {   struct retro_game_info info;
        memset(&info, 0, sizeof info);
        info.path = argv[2]; info.data = rom; info.size = (size_t)size;
        if(!p_load(&info)){ fprintf(stderr, "core refused the ROM\n"); return 3; }
    }

    /* TT_SEQ=<first>: also write every frame from <first> on as OUT-NNNNN.ppm
     * plus one line of work-RAM bytes at TT_RAM=<hex offset>,<count>. */
    {   const char *seq = getenv("TT_SEQ"), *ram = getenv("TT_RAM");
        unsigned first = seq ? (unsigned)strtoul(seq, NULL, 10) : frames + 1u;
        unsigned ro = 0u, rn = 0u;
        if(ram) sscanf(ram, "%x,%u", &ro, &rn);
        for(i = 0u; i < frames; ++i){
            g_frame = i + 1u;
            p_run();
            if(i + 1u >= first && g_rgb){
                char q[1024]; FILE *o;
                snprintf(q, sizeof q, "%s-%05u.ppm", argv[4], i + 1u);
                o = fopen(q, "wb");
                if(o){ fprintf(o, "P6\n%u %u\n255\n", g_w, g_h);
                       fwrite(g_rgb, 1u, (size_t)g_w * g_h * 3u, o); fclose(o); }
                if(rn){
                    const char *mid = getenv("TT_MEMID");
                    unsigned id = mid ? (unsigned)strtoul(mid, NULL, 10) : 2u;
                    const unsigned char *m = (const unsigned char *)p_get_mem(id);
                    size_t ms = p_get_mem_size(id); unsigned k;
                    printf("RAM %05u", i + 1u);
                    for(k = 0u; k < rn && m && ro + k < ms; ++k) printf(" %02x", m[ro + k]);
                    printf("\n");
                }
            }
        }
    }

    if(!g_rgb || !g_w || !g_h){
        fprintf(stderr, "core produced no video after %u frames\n", frames);
        return 4;
    }
    f = fopen(argv[4], "wb");
    if(!f){ fprintf(stderr, "cannot write %s\n", argv[4]); return 2; }
    fprintf(f, "P6\n%u %u\n255\n", g_w, g_h);
    fwrite(g_rgb, 1u, (size_t)g_w * g_h * 3u, f);
    fclose(f);

    p_unload(); p_deinit(); free(rom); free(g_rgb); dlclose(core);
    printf("LIBRETRO_SHOT rom=%s frames=%u size=%ux%u fmt=%u out=%s\n",
           argv[2], frames, g_w, g_h, g_fmt, argv[4]);
    return 0;
}
