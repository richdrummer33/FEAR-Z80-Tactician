#ifndef WIO_PLAYER_H
#define WIO_PLAYER_H
#include <stdint.h>

#define LCD_W 320
#define LCD_H 240
#define PANO_W 1024                     /* columns in a full turn */
#define TILE_W 32                       /* a tile: 32 panorama columns, stored column by column */
#define TILE_N (PANO_W / TILE_W)
#define TILE_BYTES (TILE_W * LCD_H)
#define VIEW_TILES 9                    /* most tiles one 89-degree view touches */
#define SLOTS (2 * VIEW_TILES)          /* the spot on screen + the one being loaded */
#define SECTOR 512
#define RBUF_BYTES (16 * SECTOR)
#define STRIP_W 16

/* The index, memory-mapped in the 4 MiB external flash. Little endian. */
typedef struct {
    uint32_t magic;                     /* "WIO1" */
    uint16_t nx, ny, spots, spacing;    /* grid size, panorama count, world units per cell */
    uint16_t pal[256];                  /* RGB565, bytes swapped for the LCD */
    /* then: uint32_t sector[spots]; uint16_t size[spots][TILE_N]; int16_t grid[ny][nx] */
} wio_index_t;
#define WIO_MAGIC 0x314F4957u

typedef struct {
    uint32_t frames;                    /* pictures sent to the LCD */
    uint32_t new_spots;                 /* times the shown spot changed */
    uint32_t held;                      /* passes that kept the old view: data not there yet */
    uint32_t tiles, sd_bytes, errors;
    uint32_t cyc_draw, cyc_unpack;      /* modelled, host only */
    int32_t x, y;                       /* 16.16 world units from the grid's corner */
    uint16_t yaw, shown_yaw;            /* 65536 = a turn, growing to the right, 0 = east */
    int32_t want_spot, shown_spot;
} wio_stats_t;

int wio_init(const void *flash, float x, float y, uint16_t yaw, float walk, float turn_deg);
void wio_frame(void);
const wio_stats_t *wio_stats(void);
uint32_t wio_ram_bytes(void);
#endif
