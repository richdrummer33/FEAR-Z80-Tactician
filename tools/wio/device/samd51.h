/* The few SAMD51 registers the Wio build uses. Numbers from the SAM D5x
 * datasheet, DS60001507N; the section is given for each unit. All access goes
 * through these functions, so that wio_model.c can stand in for the chip. */
#ifndef SAMD51_H
#define SAMD51_H
#include <stdint.h>

#ifdef WIO_MODEL
uint32_t model_read(uint32_t a, int bytes);
void model_write(uint32_t a, uint32_t v, int bytes);
#define rd8(a) ((uint8_t)model_read(a, 1))
#define rd32(a) model_read(a, 4)
#define wr8(a, v) model_write(a, v, 1)
#define wr32(a, v) model_write(a, v, 4)
#else
#define rd8(a) (*(volatile uint8_t *)(a))
#define rd32(a) (*(volatile uint32_t *)(a))
#define wr8(a, v) (*(volatile uint8_t *)(a) = (uint8_t)(v))
#define wr32(a, v) (*(volatile uint32_t *)(a) = (v))
#endif

/* 15 MCLK */
#define MCLK_APBDMASK 0x40000820u
/* 28 OSCCTRL: n = 0, 1 */
#define DPLL_CTRLA(n) (0x40001030u + (n) * 0x14)
#define DPLL_RATIO(n) (0x40001034u + (n) * 0x14)
#define DPLL_CTRLB(n) (0x40001038u + (n) * 0x14)
#define DPLL_SYNC(n) (0x4000103Cu + (n) * 0x14)
#define DPLL_STATUS(n) (0x40001040u + (n) * 0x14)
/* 14 GCLK */
#define GCLK_SYNC 0x40001C04u
#define GCLK_GEN(n) (0x40001C20u + (n) * 4)
#define GCLK_CHAN(n) (0x40001C80u + (n) * 4)
enum { SRC_DFLL = 6, SRC_DPLL0 = 7, SRC_DPLL1 = 8, GENEN = 1 << 8, CHEN = 1 << 6 };
enum { CH_DPLL0 = 1, CH_DPLL1 = 2, CH_SERCOM6 = 36, CH_SERCOM7 = 37 };
/* 11 CMCC, the 4 KB cache */
#define CMCC_CTRL 0x41006008u
/* 32 PORT: p = pin, A00 = 0, B00 = 32, ... */
#define PORT_REG(p, off) (0x41008000u + ((uint32_t)(p) >> 5) * 0x80 + (off))
#define PORT_BIT(p) (1u << ((p) & 31))
enum { DIRCLR = 0x04, DIRSET = 0x08, OUTCLR = 0x14, OUTSET = 0x18, PIN_IN = 0x20, PMUX = 0x30, PINCFG = 0x40 };
enum { PMUXEN = 1, INEN = 2, PULLEN = 4, DRVSTR = 0x40, MUX_C = 2, MUX_D = 3 };
#define PB(n) (32 + (n))
#define PC(n) (64 + (n))
#define PD(n) (96 + (n))
/* 22 DMAC */
#define DMAC_CTRL 0x4100A000u           /* 16 bits, and CRCCTRL above it */
#define DMAC_CRCSRC 0x4100A003u         /* CRCCTRL's high byte; 0 in the low one is CRC-16 over bytes */
#define DMAC_CRCSUM 0x4100A008u
#define DMAC_BASE 0x4100A034u
enum { CRC_OFF = 0, CRC_CHANNEL = 0x20 };
#define DMAC_WRB 0x4100A038u
#define DMA_CTRLA(c) (0x4100A040u + (c) * 0x10)
#define DMA_INTENSET(c) (0x4100A04Du + (c) * 0x10)
#define DMA_INTFLAG(c) (0x4100A04Eu + (c) * 0x10)
enum { DMA_ENABLE = 2, DMA_BURST = 2 << 20, TERR = 1, TCMPL = 2 };
enum { TRIG_SERCOM6_RX = 0x10, TRIG_SERCOM6_TX = 0x11, TRIG_SERCOM7_TX = 0x13 };
enum { DESC_VALID = 1, DESC_SRCINC = 1 << 10, DESC_DSTINC = 1 << 11 };
/* 35 SERCOM as SPI */
#define SERCOM6 0x43000800u
#define SERCOM7 0x43000C00u
enum { S_CTRLA = 0, S_CTRLB = 4, S_BAUD = 0x0C, S_INTFLAG = 0x18, S_SYNC = 0x1C, S_DATA = 0x28 };
enum { DRE = 1, TXC = 2, RXC = 4, RXEN = 1 << 17, CPHA = 1 << 28 };
/* ARMv7-M */
#define SYST_CSR 0xE000E010u
#define SYST_RVR 0xE000E014u
#define SYST_CVR 0xE000E018u
#define NVIC_ISER(n) (0xE000E100u + (n) * 4)
#define SCB_VTOR 0xE000ED08u
#define SCB_CPACR 0xE000ED88u
#define SCB_DEMCR 0xE000EDFCu
#define DWT_CTRL 0xE0001000u
#define DWT_CYCCNT 0xE0001004u
#endif
