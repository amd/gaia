# stb (vendored)

Two single-file, public-domain headers from https://github.com/nothings/stb,
commit `21866938dc8288aec83f31bb02e655a0d3847cd7`:

| File | Version | Used for |
|------|---------|----------|
| `stb_image.h` | 2.34 | decoding PNG, JPEG, BMP and GIF (first frame) |
| `stb_image_write.h` | 1.19 | encoding PNG |

`stb_impl.c` is the only translation unit that defines the `*_IMPLEMENTATION`
macros, and it limits the decoders to those four formats, from memory only.
Like SQLite next door, these are compiled as an OBJECT library so their warnings
stay out of gaia_core's `-Wall`/`-W4`.

Why vendored: `gaia::Image::fitWithin` shrinks a picture before it goes to a
local model (a 1400x900 screenshot crashes Qwen4 on Loom, and large images are
slow everywhere). WebP is passed through untouched: stb does not decode it.

License: public domain (Unlicense) or MIT, at your choice; see the end of each header.
