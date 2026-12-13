//! Shared GF(256) row kernels. All buffer lengths are bytes, not pixels.
#![cfg_attr(target_arch = "wasm32", no_std)]

#[cfg(target_arch = "wasm32")]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! {
    core::arch::wasm32::unreachable()
}

fn mul(mut x: u8, mut y: u8) -> u8 {
    let mut z = 0;
    while y != 0 {
        if y & 1 != 0 {
            z ^= x;
        }
        x = (x << 1) ^ if x & 128 != 0 { 0x1d } else { 0 };
        y >>= 1;
    }
    z
}

#[cfg(any(target_arch = "wasm32", test))]
fn inverse(x: u8) -> u8 {
    let mut y = x;
    for _ in 0..6 {
        y = mul(mul(y, y), x);
    }
    mul(y, y)
}

fn tables(c: u8) -> ([u8; 16], [u8; 16]) {
    (
        core::array::from_fn(|i| mul(i as u8, c)),
        core::array::from_fn(|i| mul((i << 4) as u8, c)),
    )
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn simd(out: &mut [u8], data: &[u8], lo: &[u8; 16], hi: &[u8; 16]) -> usize {
    use core::arch::x86_64::*;
    let a = _mm256_broadcastsi128_si256(_mm_loadu_si128(lo.as_ptr().cast()));
    let b = _mm256_broadcastsi128_si256(_mm_loadu_si128(hi.as_ptr().cast()));
    let mask = _mm256_set1_epi8(15);
    let mut i = 0;
    while i + 32 <= data.len() {
        let v = _mm256_loadu_si256(data.as_ptr().add(i).cast());
        let x = _mm256_shuffle_epi8(a, _mm256_and_si256(v, mask));
        let y = _mm256_shuffle_epi8(b, _mm256_and_si256(_mm256_srli_epi16(v, 4), mask));
        let dst = out.as_mut_ptr().add(i).cast();
        _mm256_storeu_si256(
            dst,
            _mm256_xor_si256(_mm256_loadu_si256(dst), _mm256_xor_si256(x, y)),
        );
        i += 32;
    }
    i
}

#[cfg(all(target_arch = "wasm32", target_feature = "simd128"))]
unsafe fn simd(out: &mut [u8], data: &[u8], lo: &[u8; 16], hi: &[u8; 16]) -> usize {
    use core::arch::wasm32::*;
    let a = v128_load(lo.as_ptr().cast());
    let b = v128_load(hi.as_ptr().cast());
    let mut i = 0;
    while i + 16 <= data.len() {
        let v = v128_load(data.as_ptr().add(i).cast());
        let x = i8x16_swizzle(a, v128_and(v, u8x16_splat(15)));
        let y = i8x16_swizzle(b, u8x16_shr(v, 4));
        let dst = out.as_mut_ptr().add(i).cast();
        v128_store(dst, v128_xor(v128_load(dst), v128_xor(x, y)));
        i += 16;
    }
    i
}

fn accumulate(out: &mut [u8], data: &[u8], c: u8, vector: bool) {
    let (lo, hi) = tables(c);
    let mut start = 0;
    #[cfg(target_arch = "x86_64")]
    if vector && is_x86_feature_detected!("avx2") {
        start = unsafe { simd(out, data, &lo, &hi) };
    }
    #[cfg(all(target_arch = "wasm32", target_feature = "simd128"))]
    if vector {
        start = unsafe { simd(out, data, &lo, &hi) };
    }
    for (dst, &x) in out[start..].iter_mut().zip(&data[start..]) {
        *dst ^= lo[(x & 15) as usize] ^ hi[(x >> 4) as usize];
    }
}

/// # Safety
/// Caller provides non-overlapping readable input and writable output for n bytes.
#[no_mangle]
pub unsafe extern "C" fn hdmi_madd(out: *mut u8, data: *const u8, n: usize, c: u8, vector: bool) {
    accumulate(
        core::slice::from_raw_parts_mut(out, n),
        core::slice::from_raw_parts(data, n),
        c,
        vector,
    )
}

// The display thread owns a separate Wasm instance from the RS workers.
// Its arena holds the RGB555 lookup table, packed bytes and RGBA pixels.
// Return the byte offset of the pixels, or zero for unsupported sizes.
#[cfg(target_arch = "wasm32")]
#[no_mangle]
pub extern "C" fn rgb555(n: usize) -> usize {
    const TABLE: usize = 32768 * 4;
    if n == 0 || n % 15 != 0 || n / 15 > (CAPACITY - TABLE - 3) / 47 {
        return 0;
    }
    let out = (TABLE + n + 3) & !3;
    // Each group reads 15 bytes and writes 32 bytes. Mask each lookup
    // to 15 bits. All accesses stay within the single bounded arena.
    unsafe {
        let table = arena().cast::<u32>();
        let src = arena().add(TABLE);
        let dst = arena().add(out).cast::<u32>();
        for i in 0..n / 15 {
            let p = src.add(i * 15);
            let word = |j| u32::from_be(p.add(j).cast::<u32>().read_unaligned());
            let (a, b, c, d) = (word(0), word(4), word(8), word(11));
            let put = |j: usize, x: u32| {
                let pixel = table.add((x & 32767) as usize).read_unaligned();
                dst.add(i * 8 + j).write_unaligned(pixel);
            };
            put(0, a >> 17);
            put(1, a >> 2);
            put(2, (a << 13) | (b >> 19));
            put(3, b >> 4);
            put(4, (b << 11) | (c >> 21));
            put(5, c >> 6);
            put(6, d >> 15);
            put(7, d);
        }
    }
    out
}

// The browser writes one wrapped segment once and reuses it across parity rows.
#[cfg(target_arch = "wasm32")]
const CAPACITY: usize = 48 * 1024 * 1024;
#[cfg(target_arch = "wasm32")]
static mut WORK: [u8; CAPACITY] = [0; CAPACITY];
#[cfg(target_arch = "wasm32")]
#[no_mangle]
pub extern "C" fn arena() -> *mut u8 {
    core::ptr::addr_of_mut!(WORK).cast()
}

#[cfg(target_arch = "wasm32")]
#[no_mangle]
pub extern "C" fn parity(k: usize, n: usize, row: usize) -> usize {
    if k == 0 || k > 64 || row < k || row >= 255 || n == 0 || n > CAPACITY / (k + 1) {
        return 0;
    }
    let offset = k * n;
    let (data, out) =
        unsafe { core::slice::from_raw_parts_mut(arena(), offset + n) }.split_at_mut(offset);
    #[cfg(target_feature = "simd128")]
    if k == 8 && n >= 16 {
        // Aligned 1080p RGB555 segments have eight source rows. Combine
        // them in one register instead of updating the output eight times.
        // Each read stays within its n-byte row and out is disjoint.
        unsafe {
            use core::arch::wasm32::*;
            let lut = core::array::from_fn::<_, 8, _>(|i| {
                let (lo, hi) = tables(inverse((row ^ i) as u8));
                (v128_load(lo.as_ptr().cast()), v128_load(hi.as_ptr().cast()))
            });
            let mut j = 0;
            loop {
                let mut sum = u8x16_splat(0);
                for (i, &(a, b)) in lut.iter().enumerate() {
                    let v = v128_load(data.as_ptr().add(i * n + j).cast());
                    let x = i8x16_swizzle(a, v128_and(v, u8x16_splat(15)));
                    let y = i8x16_swizzle(b, u8x16_shr(v, 4));
                    sum = v128_xor(sum, v128_xor(x, y));
                }
                v128_store(out.as_mut_ptr().add(j).cast(), sum);
                if j == n - 16 {
                    break;
                }
                // Recompute overlapping bytes in the last vector for an
                // unaligned tail. The input rows are immutable.
                j = (j + 16).min(n - 16);
            }
        }
        return offset;
    }
    out.fill(0);
    for (i, chunk) in data.chunks_exact(n).enumerate() {
        accumulate(out, chunk, inverse((row ^ i) as u8), true);
    }
    offset
}

/// # Safety
/// Input consists of pixels*3 BGR bytes. The LUT has 256 bytes.
/// Output holds ceil(pixels * 3 * bits / 8) bytes and does not alias input.
#[cfg(not(target_arch = "wasm32"))]
#[no_mangle]
pub unsafe extern "C" fn hdmi_pack(
    src: *const u8,
    lut: *const u8,
    dst: *mut u8,
    pixels: usize,
    bits: usize,
) {
    let mut word = 0u32;
    let mut left = 0;
    let mut offset = 0;
    for i in 0..pixels {
        let p = src.add(3 * i);
        let v = |j| *lut.add(*p.add(j) as usize) as u32;
        let rgb = (v(2) << (bits * 2)) | (v(1) << bits) | v(0);
        word = (word << (3 * bits)) | rgb;
        left += 3 * bits;
        while left >= 8 {
            left -= 8;
            *dst.add(offset) = (word >> left) as u8;
            offset += 1;
        }
    }
    if left != 0 {
        *dst.add(offset) = (word << (8 - left)) as u8;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn inverse_and_all_coefficients() {
        let data: Vec<u8> = (0..523).map(|i| i as u8).collect();
        for c in 1..=255 {
            assert_eq!(mul(c, inverse(c)), 1);
            let expected: Vec<u8> = data.iter().map(|&x| mul(x, c) ^ 59).collect();
            for vector in [true, false] {
                let mut out = vec![59; data.len()];
                accumulate(&mut out, &data, c, vector);
                assert_eq!(out, expected);
            }
        }
    }
}
