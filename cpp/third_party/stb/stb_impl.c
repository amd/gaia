// The one translation unit that holds stb's implementations. Everything else
// includes the headers without the *_IMPLEMENTATION defines.
#define STB_IMAGE_IMPLEMENTATION
#define STBI_ONLY_PNG
#define STBI_ONLY_JPEG
#define STBI_ONLY_BMP
#define STBI_ONLY_GIF
#define STBI_NO_STDIO
#define STBI_NO_HDR
#define STBI_NO_LINEAR
// A 16384 x 16384 side is already 268 megapixels; anything past it is refused.
#define STBI_MAX_DIMENSIONS (1 << 14)
#include "stb_image.h"

#define STB_IMAGE_WRITE_IMPLEMENTATION
#define STBI_WRITE_NO_STDIO
#include "stb_image_write.h"
