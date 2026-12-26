import os
from PIL import Image
import numpy as np
from collections import deque

REF = '/home/hiyo/Descargas/referencia.png'
OUT = os.environ.get('ART_OUT', '/home/hiyo/evanclock/art_data.py')
im = np.array(Image.open(REF).convert('RGB')).astype(int)
R, G, B = im[:, :, 0], im[:, :, 1], im[:, :, 2]

# --- orange text threshold (excludes borders by using tight regions) ---
TEXT = (R > 100) & (G > 35) & (B < 125) & (R > G + 18) & (G > B + 8)
# --- exact digit ink (flat two-colour area in the reference) ---
DIGIT = (R > 190) & (G > 100) & (G < 190) & (B < 95)

def mask_rows(mask, x0, y0, x1, y1, trim=True):
    sub = mask[y0:y1 + 1, x0:x1 + 1].copy()
    ys, xs = np.where(sub)
    if len(xs) == 0:
        raise ValueError('empty mask')
    bx0, bx1 = x0 + int(xs.min()), x0 + int(xs.max())
    by0, by1 = y0 + int(ys.min()), y0 + int(ys.max())
    sub = mask[by0:by1 + 1, bx0:bx1 + 1] if trim else sub
    rows = tuple(''.join('#' if v else '.' for v in row) for row in sub)
    return {'x': bx0 if trim else x0, 'y': by0 if trim else y0, 'rows': rows}

def fmt_dict(name, d, indent='    '):
    lines = [f'{indent}{name!r}: {{', f"{indent}    'x': {d['x']}, 'y': {d['y']},", f"{indent}    'rows': ("]
    for row in d['rows']:
        lines.append(f"{indent}        {row!r},")
    lines += [f'{indent}    ),', f'{indent}}},']
    return '\n'.join(lines)

sprites = {
    'label_main': (226, 132, 393, 176),
    'ato': (222, 176, 265, 206),
    'active': (415, 153, 720, 176),
    'kanji_internal': (855, 174, 953, 217),
    'english_internal': (855, 216, 957, 242),
    'bottom1': (849, 258, 992, 280),
    'bottom2': (849, 280, 992, 290),
    'btn_stop': (312, 400, 387, 425),
    'btn_slow': (433, 400, 509, 425),
    'btn_normal': (556, 400, 654, 425),
    'btn_racing': (700, 400, 782, 425),
}
SPRITES = {}
for name, box in sprites.items():
    SPRITES[name] = mask_rows(TEXT, *box, trim=True)


def _split_glyphs(name):
    """Separa un sprite de botón en glifos por columnas vacías."""
    rows = SPRITES[name]['rows']
    w = len(rows[0])
    occupied = [any(row[x] == '#' for row in rows) for x in range(w)]
    runs = []
    x = 0
    while x < w:
        if occupied[x]:
            a = x
            while x + 1 < w and occupied[x + 1]:
                x += 1
            runs.append((a, x))
        x += 1
    return [tuple(''.join(row[a:b + 1]) for row in rows) for a, b in runs]


def _join_glyphs(glyphs, gap=3):
    return tuple(((' ' * gap).join(parts)) for parts in zip(*glyphs))


# Rótulos de botones: fuente de bloques 5x7 con trazo de 3 px (15x21 px),
# el mismo estilo pixelado de la escena. Un espacio entre número y palabra
# mide 9 px; las letras se separan 3 px. Así "1 HOUR", "2 CHRO" y "3 TEMP"
# miden 93 px y "4" mide 15 px.
_BLOCK_5X7 = {
    "1": (
        "..#..",
        ".##..",
        "..#..",
        "..#..",
        "..#..",
        "..#..",
        "#####",
    ),
    "2": (
        ".###.",
        "#...#",
        "....#",
        "...#.",
        "..#..",
        ".#...",
        "#####",
    ),
    "3": (
        ".###.",
        "#...#",
        "....#",
        "..##.",
        "....#",
        "#...#",
        ".###.",
    ),
    "4": (
        "...#.",
        "..##.",
        ".#.#.",
        "#..#.",
        "#####",
        "...#.",
        "...#.",
    ),
    "H": (
        "#...#",
        "#...#",
        "#...#",
        "#####",
        "#...#",
        "#...#",
        "#...#",
    ),
    "O": (
        ".###.",
        "#...#",
        "#...#",
        "#...#",
        "#...#",
        "#...#",
        ".###.",
    ),
    "U": (
        "#...#",
        "#...#",
        "#...#",
        "#...#",
        "#...#",
        "#...#",
        ".###.",
    ),
    "R": (
        "####.",
        "#...#",
        "#...#",
        "####.",
        "#.#..",
        "#..#.",
        "#...#",
    ),
    "C": (
        ".###.",
        "#...#",
        "#....",
        "#....",
        "#....",
        "#...#",
        ".###.",
    ),
    "T": (
        "#####",
        "..#..",
        "..#..",
        "..#..",
        "..#..",
        "..#..",
        "..#..",
    ),
    "E": (
        "#####",
        "#....",
        "#....",
        "####.",
        "#....",
        "#....",
        "#####",
    ),
    "M": (
        "#...#",
        "##.##",
        "#.#.#",
        "#.#.#",
        "#...#",
        "#...#",
        "#...#",
    ),
    "P": (
        "####.",
        "#...#",
        "#...#",
        "####.",
        "#....",
        "#....",
        "#....",
    ),
}


def _block_glyph(ch, px=3):
    pat = _BLOCK_5X7[ch]
    rows = []
    for line in pat:
        fat = ''.join(('#' if c == '#' else '.') * px for c in line)
        rows.extend([fat] * px)
    return tuple(rows)


def _label_rows(label, letter_gap=3, word_gap=9):
    words = [_join_glyphs([_block_glyph(ch) for ch in word], gap=letter_gap)
             for word in label.split(' ')]
    return _join_glyphs(words, gap=word_gap)


# Cajas nuevas: mismo extremo izquierdo/derecho global (306..788), margen
# interior horizontal de 9 px en cada caja y separación uniforme de 39 px.
# Cajas: 306..416, 456..566, 606..716 y 756..788 (111, 111, 111 y 33 px).
SPRITES['btn_hour'] = {'x': 315, 'y': 402, 'rows': _label_rows('1 HOUR')}
SPRITES['btn_chro'] = {'x': 465, 'y': 402, 'rows': _label_rows('2 CHRO')}
SPRITES['btn_temp'] = {'x': 615, 'y': 402, 'rows': _label_rows('3 TEMP')}
SPRITES['btn_four'] = {'x': 765, 'y': 402, 'rows': _label_rows('4')}

# Indicadores AM/PM: glifos A, M y P de la misma fuente de botones, con
# 3 px de separación. Se colocan sobre los segundos, ligeramente a la derecha
# del centro de los dígitos pequeños (centro en x=778, y=196).
_stop_glyphs = _split_glyphs('btn_stop')      # S T O P
_normal_glyphs = _split_glyphs('btn_normal')  # N O R M A L
_A = _normal_glyphs[4]
_M = _normal_glyphs[3]
_P = _stop_glyphs[3]
SPRITES['ampm_am'] = {'x': 763, 'y': 196, 'rows': _join_glyphs((_A, _M))}
SPRITES['ampm_pm'] = {'x': 762, 'y': 196, 'rows': _join_glyphs((_P, _M))}

# --- seven segment masks ---
def components(mask, x0, y0, x1, y1):
    sub = mask[y0:y1 + 1, x0:x1 + 1]
    H, W = sub.shape
    seen = np.zeros_like(sub, dtype=bool)
    out = []
    for yy in range(H):
        for xx in range(W):
            if sub[yy, xx] and not seen[yy, xx]:
                q = deque([(yy, xx)])
                seen[yy, xx] = True
                pts = []
                while q:
                    cy, cx = q.popleft()
                    pts.append((cy, cx))
                    for dy in (-1, 0, 1):
                        for dx in (-1, 0, 1):
                            ny, nx = cy + dy, cx + dx
                            if 0 <= ny < H and 0 <= nx < W and sub[ny, nx] and not seen[ny, nx]:
                                seen[ny, nx] = True
                                q.append((ny, nx))
                if len(pts) > 20:
                    ys = [p[0] + y0 for p in pts]
                    xs = [p[1] + x0 for p in pts]
                    out.append((min(xs), min(ys), max(xs), max(ys), len(pts)))
    return sorted(out, key=lambda c: (c[1], c[0]))

def seg_dict(mask, bbox, origin_x, origin_y):
    x0, y0, x1, y1, _ = bbox
    sub = mask[y0:y1 + 1, x0:x1 + 1]
    rows = tuple(''.join('#' if v else '.' for v in row) for row in sub)
    return {'x': x0 - origin_x, 'y': y0 - origin_y, 'rows': rows}

# Big segments from digit 0 at x=271 and middle segment G from digit 4 at x=372
BIG_ORIGIN = (271, 180)
BIG = {}
c0 = components(DIGIT, 270, 179, 358, 375)
# expected sorted by y then x: A, F, B, E?, C?, D
# classify by geometry
for bb in c0:
    x0, y0, x1, y1, area = bb
    if y1 < 205 and (x1 - x0) > 40:
        name = 'A'
    elif y0 > 345:
        name = 'D'
    elif x1 < 300 and y0 < 280:
        name = 'F'
    elif x0 > 330 and y0 < 280:
        name = 'B'
    elif x1 < 300 and y0 >= 280:
        name = 'E'
    elif x0 > 330 and y0 >= 280:
        name = 'C'
    else:
        raise ValueError(('unclassified big', bb))
    BIG[name] = seg_dict(DIGIT, bb, *BIG_ORIGIN)
# G from digit 4
c4 = components(DIGIT, 370, 260, 460, 292)
g_bb = [bb for bb in c4 if (bb[2] - bb[0]) > 40][0]
BIG['G'] = seg_dict(DIGIT, g_bb, 372, 180)
assert set(BIG) == set('ABCDEFG'), BIG.keys()

# Small segments from digit 8 at x=691
SMALL_ORIGIN = (691, 234)
SMALL = {}
c8 = components(DIGIT, 689, 232, 755, 376)
for bb in c8:
    x0, y0, x1, y1, area = bb
    if y1 < 252 and (x1 - x0) > 25:
        name = 'A'
    elif y0 > 355:
        name = 'D'
    elif x1 < 710 and y0 < 300:
        name = 'F'
    elif x0 > 735 and y0 < 300:
        name = 'B'
    elif x1 < 710 and y0 >= 300:
        name = 'E'
    elif x0 > 735 and y0 >= 300:
        name = 'C'
    elif y0 >= 292 and y1 <= 315:
        name = 'G'
    else:
        raise ValueError(('unclassified small', bb))
    SMALL[name] = seg_dict(DIGIT, bb, *SMALL_ORIGIN)
assert set(SMALL) == set('ABCDEFG'), SMALL.keys()

# Colon dots as absolute mini masks
COLON_DOTS = {}
for name, box in {
    'big_top': (462, 224, 478, 244),
    'big_bottom': (462, 312, 478, 330),
    'small_top': (672, 270, 690, 287),
    'small_bottom': (672, 328, 690, 344),
}.items():
    COLON_DOTS[name] = mask_rows(DIGIT, *box, trim=True)

# --- gradient stops from clean top band ---
stop_x = [57, 58, 59, 60] + list(range(84, 1008, 24)) + [1008, 1010, 1012, 1014, 1016]
STOPS = []
for x in stop_x:
    ys = list(range(58, 113))
    vals = im[ys, x, :]
    med = np.median(vals, axis=0).astype(int)
    STOPS.append((x, tuple(int(v) for v in med)))

header = '''# -*- coding: utf-8 -*-
"""
Datos de arte de EvanClock, derivados del estudio de referencia.png (1056x570).

Este módulo NO es una imagen ni un fondo: contiene una paleta, ~45 paradas de
degradado, mini-mapas de bits para los rótulos (fuente bitmap de píxeles) y las
formas de los siete segmentos de los dígitos. Todo lo demás (fondo, marcos,
botones, rayas, marcas, reloj) se construye con primitivas en evanclock.py.

Generado una sola vez durante el desarrollo; el programa no lee la imagen de
referencia en tiempo de ejecución.
"""

REFERENCE_SIZE = (1056, 570)

PALETTE = {
    'ink': (239, 148, 10),          # #EF940A naranja de dígitos y rótulos
    'border': (218, 152, 46),       # #DA982E marcos y bordes
    'red': (186, 1, 5),             # #BA0105 rayas y botón RACING
    'cyan': (106, 197, 155),        # #6AC59B marcas y rombos
    'black': (0, 0, 0),
    'rail': ((35, 0, 0), (106, 44, 35), (127, 41, 29), (132, 32, 18),
             (130, 32, 17), (126, 41, 29), (105, 45, 35), (34, 0, 0)),
}

# Paradas (x_base, (r, g, b)): degradado horizontal principal.
GRADIENT_STOPS = (
'''
body = header
for x, rgb in STOPS:
    body += f"    ({x}, {rgb}),\n"
body += ")\n\n"
body += "# Mini-mapas de bits: x,y absolutos en el lienzo de 1056x570.\nSPRITES = {\n"
for name, d in SPRITES.items():
    body += fmt_dict(name, d) + '\n'
body += "}\n\n"
body += "# Celdas de dígitos grandes (x de la celda, y de la celda, ancho, alto).\n"
body += "BIG_ORIGINS = (271, 372, 483, 585)\nBIG_TOP = 180\nBIG_CELL = (86, 194)\n\n"
body += "# Segmentos grandes, en coordenadas locales a la celda.\nBIG_SEGMENTS = {\n"
for name in 'ABCDEFG':
    body += fmt_dict(name, BIG[name]) + '\n'
body += "}\n\n"
body += "SMALL_ORIGINS = (691, 764)\nSMALL_TOP = 234\nSMALL_CELL = (62, 140)\n\n"
body += "# Segmentos pequeños, en coordenadas locales a la celda.\nSMALL_SEGMENTS = {\n"
for name in 'ABCDEFG':
    body += fmt_dict(name, SMALL[name]) + '\n'
body += "}\n\n"
body += "# Puntos de los dos puntos (doble punto) del reloj.\nCOLON_DOTS = {\n"
for name, d in COLON_DOTS.items():
    body += fmt_dict(name, d) + '\n'
body += "}\n"
open(OUT, 'w', encoding='utf-8').write(body)
print('wrote', OUT, len(body), 'bytes')
print('sprites:', {k: (v['x'], v['y'], len(v['rows']), len(v['rows'][0])) for k, v in SPRITES.items()})
print('big segs:', {k: (v['x'], v['y'], len(v['rows']), len(v['rows'][0])) for k, v in BIG.items()})
print('small segs:', {k: (v['x'], v['y'], len(v['rows']), len(v['rows'][0])) for k, v in SMALL.items()})
print('colons:', {k: (v['x'], v['y'], len(v['rows']), len(v['rows'][0])) for k, v in COLON_DOTS.items()})
