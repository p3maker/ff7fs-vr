// FF7FS: portable replacement for ooz's MSVC-only stdafx.h (ooz: GPL-3.0-or-later, Powzix).
// build_ooz.py makes kraken.cpp, lzna.cpp and bitknit.cpp include this header instead: fixed-width
// types, the MSVC intrinsics on GCC/Clang builtins, and the SSE2 intrinsics through SIMDe
// (MIT; NEON on ARM64, portable C elsewhere).
#pragma once
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define SIMDE_ENABLE_NATIVE_ALIASES
#include "x86/sse2.h"
#ifndef _MM_HINT_T0
#define _MM_HINT_T0 SIMDE_MM_HINT_T0
#endif

typedef unsigned char byte;
typedef uint8_t uint8;
typedef uint32_t uint32;
typedef uint64_t uint64;
typedef int64_t int64;
typedef int32_t int32;
typedef uint16_t uint16;
typedef int16_t int16;
typedef unsigned int uint;
typedef int64_t __int64;

#define __forceinline inline __attribute__((always_inline))

static inline unsigned char _BitScanReverse(unsigned long *index, uint32_t mask) {
  if (!mask) return 0;
  *index = 31 - __builtin_clz(mask);
  return 1;
}

static inline unsigned char _BitScanForward(unsigned long *index, uint32_t mask) {
  if (!mask) return 0;
  *index = __builtin_ctz(mask);
  return 1;
}

static inline uint32_t ooz_rotl32(uint32_t v, int n) {
  n &= 31;
  return n ? (v << n) | (v >> (32 - n)) : v;
}

#define _rotl(v, n) ooz_rotl32((v), (n))
#define _byteswap_ushort(x) __builtin_bswap16((uint16_t)(x))
#define _byteswap_ulong(x) __builtin_bswap32((uint32_t)(x))
#define _byteswap_uint64(x) __builtin_bswap64((uint64_t)(x))
