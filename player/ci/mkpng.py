"""A test picture without any library: 1280x720, colour bands and a white frame. python3 mkpng.py out.png"""
import struct, sys, zlib
W, H = 1280, 720
bands = [(226, 35, 58), (245, 166, 35), (46, 204, 113), (52, 152, 219), (155, 89, 182), (240, 240, 240)]
rows = []
for y in range(H):
    row = bytearray([0])
    for x in range(W):
        if x < 16 or y < 16 or x >= W - 16 or y >= H - 16:
            c = (255, 255, 255)
        else:
            c = bands[(x * len(bands)) // W]
            if (y // 60) % 2:
                c = tuple(v * 3 // 4 for v in c)
        row += bytes(c)
    rows.append(bytes(row))
raw = zlib.compress(b''.join(rows), 6)
def chunk(t, d):
    return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0)) + chunk(b'IDAT', raw) + chunk(b'IEND', b'')
open(sys.argv[1], 'wb').write(png)
