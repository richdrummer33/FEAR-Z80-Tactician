/* SPDX-License-Identifier: GPL-2.0-or-later
 *
 * QEMU plugin: a cycle clock the guest can read, and a cost per instruction.
 *
 * Cycles per instruction come from cyclebench-m4's m4_timing.c (Cortex-M4
 * tables, always the slow case). On top of that:
 *  - only the player (player=START-END) and the library code it calls count;
 *    the pretend hardware (hal=START-END) and what it calls are free;
 *  - flash=N charges N cycles for every 16-byte line of code that misses a
 *    4 KiB, 4-way, least-recently-used cache, the SAMD51's shape. 0 = no flash cost;
 *  - each time the guest enters clock_trap (trap=ADDR), the cycle count is
 *    written to its 64-bit variable (clock=ADDR).
 * At exit, out=FILE gets one line per instruction: address, runs, cycles.
 */
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <glib.h>
#include <qemu-plugin.h>
#include "m4_timing.h"

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;

typedef struct {
    uint64_t pc, end, runs, extra;      /* extra: cycles for its branch and its cache misses */
    uint64_t cycles;
    unsigned n;
    int hal, player, cond;
    uint32_t *at;
    uint16_t *cost;
} block_t;

static uint64_t now, misses, hal0, hal1, player0, player1, trap, clock_var, flash_cost, undecoded, unbounded;
static uint64_t way[64][4], used[64][4], tick;
static block_t *branch;                 /* a conditional branch waiting to see where it went */
static GPtrArray *blocks;
static GByteArray *word;
static char *out;
static int counting;                    /* whose turn it is: library code takes its caller's */

static void fetch(block_t *b)
{
    for (uint64_t l = b->pc >> 4; l <= (b->end - 1) >> 4; l++) {
        unsigned s = l & 63, old = 0, i;
        tick++;
        for (i = 0; i < 4; i++) {
            if (way[s][i] == l + 1) break;
            if (used[s][i] < used[s][old]) old = i;
        }
        if (i == 4) {
            i = old;
            way[s][i] = l + 1;
            now += flash_cost;
            b->extra += flash_cost;
            misses++;
        }
        used[s][i] = tick;
    }
}

static void on_exec(unsigned cpu, void *p)
{
    block_t *b = p;
    (void)cpu;
    if (b->player) counting = 1;
    else if (b->hal) counting = 0;
    if (branch && b->pc != branch->end) {       /* taken: the slowest pipeline refill */
        now += 3;
        branch->extra += 3;
    }
    branch = b->cond && counting ? b : NULL;
    if (b->pc == trap) {
        memcpy(word->data, &now, 8);
        if (!qemu_plugin_write_memory_vaddr(clock_var, word)) abort();
    }
    if (!counting) return;
    b->runs++;
    if (flash_cost) fetch(b);
    now += b->cycles;
}

static void on_trans(qemu_plugin_id_t id, struct qemu_plugin_tb *tb)
{
    block_t *b = g_new0(block_t, 1);
    (void)id;
    b->pc = qemu_plugin_tb_vaddr(tb);
    b->n = qemu_plugin_tb_n_insns(tb);
    b->hal = b->pc >= hal0 && b->pc < hal1;
    b->player = b->pc >= player0 && b->pc < player1;
    b->at = g_new(uint32_t, b->n);
    b->cost = g_new(uint16_t, b->n);
    for (unsigned i = 0; i < b->n; i++) {
        struct qemu_plugin_insn *in = qemu_plugin_tb_get_insn(tb, i);
        char *d = qemu_plugin_insn_disas(in);
        struct m4_timing t = m4_timing_for_disas(d);
        b->at[i] = qemu_plugin_insn_vaddr(in);
        b->cost[i] = t.cycles;
        b->cycles += t.cycles;
        b->cond = t.conditional_branch != 0;
        b->end = b->at[i] + qemu_plugin_insn_size(in);
        if (!b->hal && t.undecoded && d) { undecoded++; fprintf(stderr, "undecoded %x: %s\n", b->at[i], d); }
        if (!b->hal && t.unbounded) unbounded++;
        g_free(d);
    }
    g_ptr_array_add(blocks, b);
    qemu_plugin_register_vcpu_tb_exec_cb(tb, on_exec, QEMU_PLUGIN_CB_RW_REGS, b);
}

static void on_end(qemu_plugin_id_t id, void *p)
{
    FILE *f = out ? fopen(out, "w") : NULL;
    (void)id; (void)p;
    if (!f) return;
    fprintf(f, "# cycles %" PRIu64 " misses %" PRIu64 " undecoded %" PRIu64 " unbounded %" PRIu64 "\n",
            now, misses, undecoded, unbounded);
    for (guint i = 0; i < blocks->len; i++) {
        block_t *b = blocks->pdata[i];
        if (!b->runs) continue;
        for (unsigned k = 0; k < b->n; k++)
            fprintf(f, "%x %" PRIu64 " %" PRIu64 "\n", b->at[k], b->runs,
                    b->runs * b->cost[k] + (k == b->n - 1 ? b->extra : 0));
    }
    fclose(f);
}

QEMU_PLUGIN_EXPORT
int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info, int argc, char **argv)
{
    (void)info;
    for (int i = 0; i < argc; i++) {
        char *v = strchr(argv[i], '='), *e;
        if (!v) return -1;
        *v++ = 0;
        if (!strcmp(argv[i], "hal")) { hal0 = strtoull(v, &e, 0); hal1 = strtoull(e + 1, NULL, 0); }
        else if (!strcmp(argv[i], "player")) { player0 = strtoull(v, &e, 0); player1 = strtoull(e + 1, NULL, 0); }
        else if (!strcmp(argv[i], "trap")) trap = strtoull(v, NULL, 0) & ~1ull;
        else if (!strcmp(argv[i], "clock")) clock_var = strtoull(v, NULL, 0);
        else if (!strcmp(argv[i], "flash")) flash_cost = strtoull(v, NULL, 0);
        else if (!strcmp(argv[i], "out")) out = g_strdup(v);
        else return -1;
    }
    blocks = g_ptr_array_new();
    word = g_byte_array_new();
    g_byte_array_set_size(word, 8);
    qemu_plugin_register_vcpu_tb_trans_cb(id, on_trans);
    qemu_plugin_register_atexit_cb(id, on_end, NULL);
    return 0;
}
