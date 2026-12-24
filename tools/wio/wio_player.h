#ifndef WIO_PLAYER_H
#define WIO_PLAYER_H
#include <stdint.h>

#define LCD_W 320
#define LCD_H 240
#define PANO_W 1024                     /* columns in a full turn */
#define TILE_W 32                       /* a tile: 32 panorama columns, stored column by column */
#define TILE_N (PANO_W / TILE_W)
#define TILE_BYTES (TILE_W * LCD_H)
/* After a tile's pixels: which surfaces each column crosses, top to bottom.
 * first[33] says where a column's runs start; run i begins at row[i] and
 * depth[i] tells its distance r from the spot, in level world units:
 *   a wall (and sky, 0):  depth = 2^19 / r
 *   a floor or ceiling:   depth = 0x8000 | 2^24 / (height from the eye * PANO_R);
 *                         r then follows from the row
 * Laid out so that no byte value can reach outside the slot. */
#define RUNS 256
typedef struct { uint8_t first[TILE_W + 2], row[RUNS]; uint16_t depth[RUNS]; } wio_runs_t;
#define SLOT_BYTES (TILE_BYTES + sizeof(wio_runs_t))
#define PANO_R 162.97466f               /* the panorama's radius = the focal length, pixels */
#define VIEW_TILES 9                    /* most tiles one 89-degree view touches */
#define SLOTS (2 * VIEW_TILES)          /* the spot on screen + the one being loaded */
#define SECTOR 512
#define RBUF_BYTES (14 * SECTOR)
#define STRIP_W 8
#define EDGE 6                          /* black columns at each side, see scroll() */

/* The index, in the chip's own flash behind the program. Little endian. */
typedef struct {
    uint32_t magic;                     /* "WIO5" */
    uint16_t nx, ny, spots, spacing;    /* walking grid, panorama count, world units per cell */
    uint8_t eye_key, eye_strength, eye_most, spare;     /* the eye adjusting, see look_around(); strength 0: it does not */
    uint8_t pal[256][4];                /* red, green, blue, 0 */
    /* then: uint32_t sector[spots]; uint8_t len[spots][TILE_N / 2] (sectors a tile
     * takes, two to a byte, low half first); uint16_t cell[spots][3] (where
     * each was baked: column, row, eye height), grid[ny][nx] (the spot nearest a cell, 0xFFFF: a wall) */
} wio_index_t;
#define WIO_MAGIC 0x354F4957u

typedef struct {
    uint32_t frames;                    /* pictures sent to the LCD */
    uint32_t new_spots;                 /* times the shown spot changed */
    uint32_t held;                      /* passes that kept the old view: data not there yet */
    uint32_t tiles, sd_bytes, errors;
    uint32_t cyc_draw, cyc_unpack;      /* modelled, host only */
    int32_t x, y;                       /* 16.16 world units from the grid's corner */
    int32_t z;                          /* eye height, 16.16 */
    uint32_t expo;                      /* the picture is this much brighter, 256 = as baked */
    uint16_t yaw, shown_yaw;            /* 65536 = a turn, growing to the right, 0 = east */
    int32_t want_spot, shown_spot;
    uint32_t slides, mixed;             /* times the panel slid the picture; whether the last one slid half drawn */
} wio_stats_t;

int wio_init(const void *flash, float x, float y, uint16_t yaw, float walk, float turn_deg);
void wio_frame(void);
/* The player's own taste, at any time: 0, 1, 1 is as baked. dark: this much, of 255, is
 * taken off (or, below 0, added), white staying white; bright: scales it all; eyes: 0 stops
 * them adjusting. */
void wio_tune(int dark, float bright, int eyes);
void wio_ease(float turn_deg, float up, float down, float tap);     /* degrees a second; how fast a turn gathers speed and stops, a second; 0: at once. tap: seconds it begins slowly */
void wio_slow(int on);                  /* walk at half speed and turn by a third less; sprinting wins */
void wio_slide(int on);                 /* turn by the panel's own scrolling during redraws; between wio_frame()s only. On at first */
const wio_stats_t *wio_stats(void);
#ifdef WIO_HOST
int wio_look(int spot, float x, float y, float z, uint16_t yaw);     /* tests: draw this */
void wio_warp(int on);
void wio_expose(uint32_t expo);
#endif
uint32_t wio_ram_bytes(void);
void *wio_ram(void);                    /* that memory: free for anyone until wio_init() */
#endif
