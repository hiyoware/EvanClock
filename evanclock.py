#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
evanclock: reloj de terminal que reproduce la composición de referencia.png
(1056x570) dibujándola por completo con código (Pillow) y mostrándola mediante
el protocolo de gráficos de kitty.

- No lee ninguna imagen en tiempo de ejecución: el fondo, marcos, botones,
  marcas, tipografía de píxeles y dígitos de 7 segmentos se construyen desde
  art_data.py y las primitivas de este archivo.
- El reloj usa la hora local real: HH:MM en grande y ss en pequeño. La tecla 1
  activa HOUR; si ya está activo, alterna entre formato 24h y 12h (en 12h
  muestra AM/PM sobre los segundos) y recuerda la preferencia.
- La tecla 2 activa CHRO, un cronómetro MM:SS grande con centésimas pequeñas
  (espacio inicia/pausa); al salir del modo se cancela. La tecla 3 activa TEMP,
  un temporizador de cuenta regresiva: con la cuenta detenida las flechas
  ajustan (arriba/abajo ±1 min, izquierda/derecha ±1 seg); el espacio inicia
  y pausa; al llegar a cero los dígitos parpadean y se repite el pitido
  hasta pulsar la barra. No hay tecla para las horas (máximo 99:59:59).
  El botón 4 es ALRM: al entrar muestra 00:00; ↑/↓ ajustan las horas
  (00-23) y →/← los minutos (00-59); Space confirma la alarma, que se
  dispara al llegar al minuto programado (cuando los segundos llegan a
  00) con pitido repetitivo y notificación nativa; al sonar solo Space
  tiene efecto. Los modos son excluyentes y el relleno rojo del botón
  activo se indica; el botón ALRM se muestra verde mientras la alarma
  esté confirmada. Al abrir siempre está activo HOUR.
- Se adapta a cualquier tamaño en píxeles manteniendo proporción 1056:570 y
  centrando la escena con barras negras.
"""

from __future__ import annotations

import argparse
import base64
import bisect
import datetime as _dt
import fcntl
import io
import json
import math
import os
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import termios
import time
from typing import Callable, Iterable, Sequence

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import art_data as A

_FONTS_DIR = Path(__file__).with_name("fonts")
_FONT_JP = _FONTS_DIR / "ShipporiMinchoB1-ExtraBold.ttf"
_FONT_EN = _FONTS_DIR / "Arimo-Bold.ttf"
_font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def _label_font(px: int, kind: str = "jp") -> ImageFont.FreeTypeFont:
    px = max(1, int(px))
    key = (kind, px)
    f = _font_cache.get(key)
    if f is None:
        path = _FONT_JP if kind == "jp" else _FONT_EN
        f = ImageFont.truetype(str(path), px)
        _font_cache[key] = f
    return f

# --------------------------------------------------------------------------
# Constantes de composición (coordenadas base 1056x570, píxeles inclusivos)
# --------------------------------------------------------------------------

FULL_W, FULL_H = A.REFERENCE_SIZE  # 1056 x 570

INK = A.PALETTE["ink"]              # (239, 148, 10) dígitos y kanji principal
BORDER = A.PALETTE["border"]        # (218, 152, 46) marcos
RED = A.PALETTE["red"]              # (186, 1, 5) rayas y RACING
CYAN = (123, 186, 153)              # marcas, ticks y rombos
UI_TEXT = (221, 151, 50)            # rótulos pequeños
BTN_TEXT = (233, 150, 31)           # texto de botones
BLACK = (0, 0, 0)
MARK = (3, 1, 0)

# Cajas de las capas dinámicas (dígitos + dos puntos), en coordenadas base.
OV_BOX = (270, 179, 827, 375)        # x0, y0, x1(excl), y1(excl)
OV_BIG_BOX = (268, 177, 674, 377)    # cuatro dígitos grandes + dos puntos
OV_SMALL_BOX = (674, 193, 828, 377)  # dos pequeños, dos puntos y AM/PM

# Mapa de segmentos por dígito: A=arriba, B=sup-der, C=inf-der, D=abajo,
# E=inf-izq, F=sup-izq, G=centro.
DIGIT_SEGMENTS = {
    "0": "ABCDEF",
    "1": "BC",
    "2": "ABGED",
    "3": "ABGCD",
    "4": "FGBC",
    "5": "AFGCD",
    "6": "AFGECD",
    "7": "ABC",
    "8": "ABCDEFG",
    "9": "ABFGCD",
}

# Botones (coordenadas base). Mismo espacio global x=306..866 y altura
# y=396..446; cajas de 110, 110, 110 y 110 px, margen horizontal
# interior de 9 px para los rótulos y separación uniforme de 39 px.
BUTTONS = (
    {"name": "HOUR", "rect": (306, 396, 416, 446), "sprite": "btn_hour"},
    {"name": "CHRO", "rect": (456, 396, 566, 446), "sprite": "btn_chro"},
    {"name": "TEMP", "rect": (606, 396, 716, 446), "sprite": "btn_temp"},
    {"name": "ALRM", "rect": (756, 396, 866, 446), "sprite": "btn_alrm"},
)

MODE_HOUR = "HOUR"
MODE_CHRO = "CHRO"
MODE_TEMP = "TEMP"
MODE_ALRM = "ALRM"

# Máximo de la cuenta regresiva: 99 horas, 59 minutos, 59 segundos
# (en centésimas: 99:59:59.99).
MAX_TEMP_CS = (99 * 3600 + 59 * 60 + 59) * 100

# Marcas alineadas con los bordes de cada caja (x0 y x1-2 para trazos de 3 px).
BUTTON_EDGE_TICKS = tuple(
    x for b in BUTTONS for x in (b["rect"][0], b["rect"][2] - 2)
)

HOUR_FORMAT_24 = "24h"
HOUR_FORMAT_12 = "12h"


def _config_path() -> str:
    """Ruta del estado persistente (respeta XDG_CONFIG_HOME)."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config"
    )
    return os.path.join(base, "evanclock", "state.json")


def load_hour_format() -> str:
    """Lee el formato guardado ('24h' o '12h'); por defecto, '24h'."""
    try:
        with open(_config_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        value = data.get("hour_format")
        if value in (12, "12", "12h"):
            return HOUR_FORMAT_12
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return HOUR_FORMAT_24


def save_hour_format(fmt: str) -> None:
    """Guarda el formato de forma atómica; un fallo de escritura no detiene el reloj."""
    value = HOUR_FORMAT_12 if fmt == HOUR_FORMAT_12 else HOUR_FORMAT_24
    path = _config_path()
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"hour_format": value}, fh)
            fh.write("\n")
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


# --------------------------------------------------------------------------
# Geometría del fondo: bordes dentados del degradado y del panel
# --------------------------------------------------------------------------

# Bordes diagonales (lineales, no escalonados)
def R_EDGE(y: int) -> int:
    # cuña roja izquierda: (205,218) -> (564,101)
    if y < 205:
        return 218
    return int(round(218.0 + (y - 205.0) * (101.0 - 218.0) / (564.0 - 205.0)))


def L_EDGE(y: int) -> int:
    # franja diagonal inferior, borde izquierdo: (390,225) -> (564,162)
    if y < 390:
        return 225
    return int(round(225.0 + (y - 390.0) * (162.0 - 225.0) / (564.0 - 390.0)))


def Q_EDGE(y: int) -> int:
    # franja diagonal inferior, borde derecho: (468,257) -> (561,224)
    if y < 468:
        return 257
    return int(round(257.0 + (y - 468.0) * (224.0 - 257.0) / (561.0 - 468.0)))

# Contorno naranja del panel principal en la zona de la escalera superior
# (filas 128..149). Cada fila es una tupla de tramos [x0, x1] inclusivos.
STAIR_SPANS: dict[int, tuple[tuple[int, int], ...]] = {
    129: ((396, 398),),
    130: ((396, 398),),
    131: ((396, 399),),
    132: ((396, 399),),
    133: ((396, 399),),
    134: ((396, 400),),
    135: ((399, 401),),
    136: ((399, 401),),
    137: ((399, 401),),
    138: ((399, 401),),
    139: ((399, 401),),
    140: ((400, 402),),
    141: ((402, 403),),
    142: ((402, 404),),
    143: ((402, 405),),
    144: ((402, 406),),
    145: ((402, 406),),
    146: ((402, 406),),
    147: ((405, 407),),
    148: ((405, 407),),
    149: ((405, 407),),
}
# Borde izquierdo del relleno negro junto a la escalera (x límite superior).
STAIR_INNER_LEFT = {129: 396, 135: 399, 141: 402, 147: 405}


def _merge_intervals(ivs: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for a, b in sorted((a, b) for a, b in ivs if b >= a):
        if out and a <= out[-1][1] + 1:
            if b > out[-1][1]:
                out[-1][1] = b
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def _subtract_intervals(
    ivs: Iterable[tuple[int, int]], cuts: Iterable[tuple[int, int]]
) -> list[tuple[int, int]]:
    cut_list = _merge_intervals(cuts)
    res: list[tuple[int, int]] = []
    for a, b in _merge_intervals(ivs):
        cur = [(a, b)]
        for c, d in cut_list:
            nxt: list[tuple[int, int]] = []
            for s, e in cur:
                if d < s or c > e:
                    nxt.append((s, e))
                    continue
                if s < c:
                    nxt.append((s, c - 1))
                if d < e:
                    nxt.append((d + 1, e))
            cur = nxt
        res.extend(cur)
    return _merge_intervals(res)


def gradient_runs(y: int) -> list[tuple[int, int]]:
    """Tramos [x0,x1] de degradado visibles en la fila base y."""
    ivs: list[tuple[int, int]] = []
    # Cuerpo superior con esquinas superiores achaflanadas.
    if 30 <= y <= 467:
        if y <= 31:
            ivs.append((60, 1013))
        elif y == 32:
            ivs.append((59, 1013))
        else:
            ivs.append((57, 1016))
    # Cuña roja que baja hasta el borde inferior.
    if y >= 468:
        ivs.append((57, R_EDGE(y)))
    # Franja diagonal inferior (desde que asoma bajo el panel).
    if y >= 390:
        ivs.append((L_EDGE(y), Q_EDGE(y)))
    # Banda inferior y borde derecho.
    if 480 <= y <= 482:
        ivs.append((264, 1016))
    elif 483 <= y <= 485:
        ivs.append((264, 1013))
    if 468 <= y <= 482:
        ivs.append((1011, 1016))

    cuts: list[tuple[int, int]] = []
    # Hueco negro en cuña entre la zona roja y el panel/franja.
    if 205 <= y <= 389:
        cuts.append((R_EDGE(y) + 1, 254))
    elif y >= 390:
        cuts.append((R_EDGE(y) + 1, L_EDGE(y) - 1))
    # Hueco bajo el panel (derecha de la franja / del cuerpo inferior).
    if 389 <= y <= 467:
        cuts.append((831, 1010))
    elif 468 <= y <= 479:
        cuts.append((Q_EDGE(y) + 1, 1010))

    ivs = _subtract_intervals(ivs, cuts)

    # Brazo diagonal que une la cuña roja con la franja (y = x/2 + 389..405).
    if 439 <= y <= 507:
        xa = max(100, 2 * (y - 405))
        xb = min(205, 2 * (y - 389))
        if xb >= xa:
            ivs = _merge_intervals(list(ivs) + [(xa, xb)])
    return ivs


# --------------------------------------------------------------------------
# Pintor: primitivas en coordenadas base escaladas a la imagen destino
# --------------------------------------------------------------------------

class Painter:
    """Dibuja primitivas definidas en píxeles base sobre una imagen escalada.

    ex, ey: píxeles destino por píxel base (pueden incluir supermuestreo).
    ox, oy: origen en píxeles destino de la coordenada base (0,0).
    """

    def __init__(self, img: Image.Image, ex: float, ey: float, ox: int = 0, oy: int = 0,
                 alarm_visual: bool = False):
        self.img = img
        self.draw = ImageDraw.Draw(img)
        self.ex = ex
        self.ey = ey
        self.ox = ox
        self.oy = oy
        self.rgba = img.mode == "RGBA"
        self.alarm_visual = alarm_visual
        self._gray_override = False

    def X(self, bx: float) -> int:
        return int(round(bx * self.ex)) - self.ox

    def Y(self, by: float) -> int:
        return int(round(by * self.ey)) - self.oy

    def _map(self, color: Sequence[int]) -> tuple[int, ...]:
        col = tuple(color[:3])
        if not self.alarm_visual:
            return col
        if col == (0, 0, 0):
            return col
        if self._gray_override:
            return ALARM_INTERNAL_GRAY
        return VIVID_RED

    def _fill(self, color: Sequence[int]):
        col = self._map(color)
        if self.rgba:
            if len(color) == 4:
                return (col[0], col[1], col[2], color[3])
            return (col[0], col[1], col[2], 255)
        return col

    def rect(self, x0: float, y0: float, x1: float, y1: float, color: Sequence[int]) -> None:
        """Rectángulo de píxeles base inclusivos [x0..x1] x [y0..y1]."""
        X0, X1 = self.X(x0), self.X(x1 + 1)
        Y0, Y1 = self.Y(y0), self.Y(y1 + 1)
        if X1 <= X0:
            X1 = X0 + 1
        if Y1 <= Y0:
            Y1 = Y0 + 1
        self.draw.rectangle([X0, Y0, X1 - 1, Y1 - 1], fill=self._fill(color))

    def bitmap(self, rows: Sequence[str], bx: float, by: float, color: Sequence[int], smooth: bool = False) -> None:
        """Pega un mapa de bits ('#' = tinta). smooth=True suaviza bordes diagonales."""
        h = len(rows)
        w = len(rows[0])
        X0, Y0 = self.X(bx), self.Y(by)
        X1, Y1 = self.X(bx + w), self.Y(by + h)
        mw, mh = X1 - X0, Y1 - Y0
        if mw <= 0 or mh <= 0:
            return
        m = Image.new("L", (w, h), 0)
        mp = m.load()
        for j, row in enumerate(rows):
            for i, ch in enumerate(row):
                if ch == "#":
                    mp[i, j] = 255
        if smooth:
            # Supermuestreo para antialias en diagonales manteniendo nitidez general.
            ss = 4
            big = m.resize((w * ss, h * ss), Image.Resampling.NEAREST)
            m = big.resize((max(1, mw), max(1, mh)), Image.Resampling.LANCZOS)
        elif (mw, mh) != (w, h):
            m = m.resize((mw, mh), Image.Resampling.NEAREST)
        src = Image.new("RGBA" if self.rgba else "RGB", (mw, mh), self._fill(color))
        self.img.paste(src, (X0, Y0), m)

    def _hex_poly(self, rows: Sequence[str], bx: float, by: float):
        """Calcula hexagono ideal (6 vertices) a partir del bitmap del segmento."""
        h = len(rows)
        w = len(rows[0])
        # bounding box de tinta
        ys = [r for r,row in enumerate(rows) if '#' in row]
        if not ys:
            return None
        y0, y1 = ys[0], ys[-1]
        # extents per row
        lefts = []
        rights = []
        for r in range(y0, y1+1):
            row = rows[r]
            if '#' in row:
                lefts.append(row.index('#'))
                rights.append(len(row)-1-row[::-1].index('#'))
        if not lefts:
            return None
        x0 = min(lefts)
        x1 = max(rights)
        ink_w = x1 - x0 + 1
        ink_h = y1 - y0 + 1
        # determinar orientacion
        horizontal = ink_w >= ink_h
        if horizontal:
            # vertices: left tip, top-left, top-right, right tip, bottom-right, bottom-left
            # punta derecha = espejo exacto de la izquierda
            top_left = rows[y0].index('#')
            bot_left = rows[y1].index('#')
            inset_l = (top_left + bot_left) / 2.0
            inset_r = (x0 + x1 + 1) - (inset_l - x0)  # espejo
            cy = (y0 + y1) / 2.0
            pts = [
                (bx + x0,        by + cy),
                (bx + inset_l,   by + y0),
                (bx + inset_r,   by + y0),
                (bx + x1 + 1,    by + cy),
                (bx + inset_r,   by + y1 + 1),
                (bx + inset_l,   by + y1 + 1),
            ]
        else:
            # vertical: top tip, top-right, bottom-right, bottom tip, bottom-left, top-left
            # find inset at top/bottom
            top_row = rows[y0]
            bot_row = rows[y1]
            top_left = top_row.index('#')
            top_right = len(top_row) - 1 - top_row[::-1].index('#')
            bot_left = bot_row.index('#')
            bot_right = len(bot_row) - 1 - bot_row[::-1].index('#')
            top_cy = (top_left + top_right + 1) / 2.0
            bot_cy = (bot_left + bot_right + 1) / 2.0
            cx = (x0 + x1 + 1) / 2.0
            # use center of tip
            tip_top_x = (top_left + top_right + 1) / 2.0
            tip_bot_x = (bot_left + bot_right + 1) / 2.0
            inset_t = y0
            inset_b = y1 + 1
            # find the row where full width starts (shoulder)
            # top shoulder
            shoulder_top = y0
            for r in range(y0, y1+1):
                row = rows[r]
                l = row.index('#'); rr = len(row)-1-row[::-1].index('#')
                if (rr-l+1) >= (ink_w - 1):
                    shoulder_top = r
                    break
            shoulder_bot = y1
            for r in range(y1, y0-1, -1):
                row = rows[r]
                l = row.index('#'); rr = len(row)-1-row[::-1].index('#')
                if (rr-l+1) >= (ink_w - 1):
                    shoulder_bot = r
                    break
            pts = [
                (bx + tip_top_x, by + y0),
                (bx + x1 + 1,    by + shoulder_top),
                (bx + x1 + 1,    by + shoulder_bot + 1),
                (bx + tip_bot_x, by + y1 + 1),
                (bx + x0,        by + shoulder_bot + 1),
                (bx + x0,        by + shoulder_top),
            ]
        return pts

    def hex_segment(self, rows: Sequence[str], bx: float, by: float, color: Sequence[int]) -> None:
        """Dibuja un segmento como hexagono vectorial AA en resolucion final."""
        pts = self._hex_poly(rows, bx, by)
        if not pts:
            self.bitmap(rows, bx, by, color, smooth=True)
            return
        # transformar a pixeles finales
        fpts = [(self.X(p[0]), self.Y(p[1])) for p in pts]
        # bounding box final
        xs = [p[0] for p in fpts]
        ys = [p[1] for p in fpts]
        minx, maxx = min(xs), max(xs)
        miny, maxy = min(ys), max(ys)
        fw = max(1, maxx - minx)
        fh = max(1, maxy - miny)
        ss = 4
        pad = ss * 2
        mask = Image.new('L', (fw * ss + pad * 2, fh * ss + pad * 2), 0)
        md = ImageDraw.Draw(mask)
        spts = [((p[0] - minx) * ss + pad, (p[1] - miny) * ss + pad) for p in fpts]
        md.polygon(spts, fill=255)
        mask = mask.resize((fw + pad*2//ss, fh + pad*2//ss), Image.Resampling.LANCZOS)
        # paste
        fill_col = self._fill(color)
        src = Image.new("RGBA" if self.rgba else "RGB", mask.size, fill_col)
        ox = minx - pad//ss
        oy = miny - pad//ss
        # clip to image
        self.img.paste(src, (ox, oy), mask)


# --------------------------------------------------------------------------
# Degradado horizontal y máscara de silueta (se construyen una vez)
# --------------------------------------------------------------------------

_GRAD_MASK_BASE: Image.Image | None = None
_STRIPE_BASE: Image.Image | None = None
_STRIPE_BASE_DIM: Image.Image | None = None
_STRIPE_BASE_GRAY: Image.Image | None = None
_STRIPE_BASE_VIVID: Image.Image | None = None

DIM_BORDER = (85, 85, 85)
DIM_INK = (85, 85, 85)
DIM_UI = (85, 85, 85)

VIVID_RED = (248, 10, 9)    # #F80A09
DARK_RED = (148, 10, 11)    # #940A0B
ALARM_INTERNAL_GRAY = (85, 85, 85)
_STOPS_X = [p[0] for p in A.GRADIENT_STOPS]
_STOPS_C = [p[1] for p in A.GRADIENT_STOPS]


def _gradient_mask_base() -> Image.Image:
    global _GRAD_MASK_BASE
    if _GRAD_MASK_BASE is None:
        img = Image.new("L", (FULL_W, FULL_H), 0)
        d = ImageDraw.Draw(img)
        for y in range(FULL_H):
            for x0, x1 in gradient_runs(y):
                x0 = max(0, x0)
                x1 = min(FULL_W - 1, x1)
                if x1 >= x0:
                    d.line([(x0, y), (x1, y)], fill=255)
        _GRAD_MASK_BASE = img
    return _GRAD_MASK_BASE


def _gradient_row(width: int, ex: float) -> Image.Image:
    """Fila RGB de 'width' píxeles muestreando el degradado por x base."""
    row = Image.new("RGB", (width, 1))
    px = row.load()
    xs, cols = _STOPS_X, _STOPS_C
    n = len(xs)
    for tx in range(width):
        bx = (tx + 0.5) / ex - 0.5
        if bx <= xs[0]:
            px[tx, 0] = cols[0]
            continue
        if bx >= xs[-1]:
            px[tx, 0] = cols[-1]
            continue
        i = bisect.bisect_right(xs, bx) - 1
        if i >= n - 1:
            px[tx, 0] = cols[-1]
            continue
        t = (bx - xs[i]) / (xs[i + 1] - xs[i])
        c0, c1 = cols[i], cols[i + 1]
        px[tx, 0] = (
            int(round(c0[0] + (c1[0] - c0[0]) * t)),
            int(round(c0[1] + (c1[1] - c0[1]) * t)),
            int(round(c0[2] + (c1[2] - c0[2]) * t)),
        )
    return row


def _stripe_pattern() -> Image.Image:
    """Bloque de rayas rojas/negras en diagonal (36x69 píxeles base)."""
    global _STRIPE_BASE
    if _STRIPE_BASE is None:
        w, h = 36, 69
        img = Image.new("RGB", (w, h), BLACK)
        px = img.load()
        red = (186, 3, 3)
        for j in range(h):
            y = 174 + j
            for i in range(w):
                x = 957 + i
                if (x + y + 8) % 30 < 18:
                    px[i, j] = red
        _STRIPE_BASE = img
    return _STRIPE_BASE


def _stripe_pattern_dim() -> Image.Image:
    """Bloque de rayas atenuadas (apagado) para la caja EXTERNAL."""
    global _STRIPE_BASE_DIM
    if _STRIPE_BASE_DIM is None:
        w, h = 36, 69
        img = Image.new("RGB", (w, h), BLACK)
        px = img.load()
        red = (85, 85, 85)
        for j in range(h):
            y = 306 + j
            for i in range(w):
                x = 957 + i
                if (x + y + 8) % 30 < 18:
                    px[i, j] = red
        _STRIPE_BASE_DIM = img
    return _STRIPE_BASE_DIM


def _stripe_pattern_gray() -> Image.Image:
    """Franjas grises (para INTERNAL en aspecto de alarma)."""
    global _STRIPE_BASE_GRAY
    if _STRIPE_BASE_GRAY is None:
        w, h = 36, 69
        img = Image.new("RGB", (w, h), BLACK)
        px = img.load()
        col = ALARM_INTERNAL_GRAY
        for j in range(h):
            y = 174 + j
            for i in range(w):
                x = 957 + i
                if (x + y + 8) % 30 < 18:
                    px[i, j] = col
        _STRIPE_BASE_GRAY = img
    return _STRIPE_BASE_GRAY


def _stripe_pattern_vivid() -> Image.Image:
    """Franjas rojo vivo (para EXTERNAL en aspecto de alarma)."""
    global _STRIPE_BASE_VIVID
    if _STRIPE_BASE_VIVID is None:
        w, h = 36, 69
        img = Image.new("RGB", (w, h), BLACK)
        px = img.load()
        col = VIVID_RED
        for j in range(h):
            y = 306 + j
            for i in range(w):
                x = 957 + i
                if (x + y + 8) % 30 < 18:
                    px[i, j] = col
        _STRIPE_BASE_VIVID = img
    return _STRIPE_BASE_VIVID


# --------------------------------------------------------------------------
# Composición de la escena estática (sin los dígitos del reloj)
# --------------------------------------------------------------------------

def _paint_rail(p: Painter) -> None:
    rail = (
        (44, (35, 0, 0)),
        (45, (106, 46, 38)),
        (46, (127, 42, 31)),
        (47, (132, 33, 18)),
        (48, (130, 34, 16)),
        (49, (128, 42, 30)),
        (50, (106, 46, 39)),
        (51, (36, 0, 0)),
        (52, (16, 0, 0)),
    )
    for x, c in rail:
        p.rect(x, 36, x, 569, c)
    p.rect(44, 35, 50, 35, (11, 0, 0))


def _draw_smooth_poly(p: Painter, pts, color):
    """Dibuja un poligono vectorial suave (4x + LANCZOS) en coords base."""
    fpts = [(p.X(x), p.Y(y)) for x, y in pts]
    xs = [pt[0] for pt in fpts]
    ys = [pt[1] for pt in fpts]
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    fw = max(1, maxx - minx)
    fh = max(1, maxy - miny)
    ss = 4
    pad = ss * 2
    mask = Image.new('L', (fw * ss + pad * 2, fh * ss + pad * 2), 0)
    md = ImageDraw.Draw(mask)
    spts = [((pt[0] - minx) * ss + pad, (pt[1] - miny) * ss + pad) for pt in fpts]
    md.polygon(spts, fill=255)
    mask = mask.resize((fw + pad * 2 // ss, fh + pad * 2 // ss), Image.Resampling.LANCZOS)
    fill_col = p._fill(color)
    src = Image.new("RGBA" if p.rgba else "RGB", mask.size, fill_col)
    ox = minx - pad // ss
    oy = miny - pad // ss
    p.img.paste(src, (ox, oy), mask)


def _paint_panel(p: Painter) -> None:
    # --- relleno negro interior ---
    # Zona etiqueta: borde derecho inclinado liso (junto a まで)
    p.rect(222, 129, 395, 149, BLACK)
    _draw_smooth_poly(p, [(395, 129), (399, 129), (408, 150), (395, 150)], BLACK)
    p.rect(222, 150, 404, 152, BLACK)
    p.rect(222, 153, 1007, 209, BLACK)
    p.rect(258, 210, 1007, 386, BLACK)

    # --- bordes naranjas ---
    # Etiqueta: borde izquierdo y borde superior.
    p.rect(219, 127, 221, 209, BORDER)
    p.rect(220, 126, 397, 126, BORDER)
    p.rect(219, 127, 398, 127, BORDER)
    p.rect(219, 128, 399, 128, BORDER)
    # Escalera superior: linea inclinada lisa (vectorial, no escalonada)
    _draw_smooth_poly(p, [(396, 129), (399, 129), (408, 150), (405, 150)], BORDER)
    # Margen negro a la izquierda de la etiqueta (entre el degradado y el borde).
    p.rect(208, 129, 218, 173, (9, 0, 0))
    p.rect(206, 132, 207, 170, (104, 55, 32))
    p.rect(207, 129, 207, 173, (42, 8, 2))
    p.rect(206, 129, 206, 131, (126, 80, 44))
    # Borde superior principal, derecho y esquinas.
    p.rect(405, 150, 1007, 152, BORDER)
    p.rect(1008, 153, 1010, 386, BORDER)
    p.rect(222, 210, 257, 212, BORDER)
    p.rect(255, 213, 257, 388, BORDER)
    p.rect(258, 387, 1007, 389, BORDER)
    p.rect(1008, 387, 1010, 389, (14, 1, 0))


def _paint_info_boxes(img: Image.Image, p: Painter) -> None:
    alarm = p.alarm_visual
    # --- caja 1: 内部 / INTERNAL + rayas ---
    if alarm:
        p._gray_override = True
    p.rect(846, 171, 995, 245, BORDER)
    p.rect(849, 174, 992, 242, BLACK)
    X0, Y0, X1, Y1 = p.X(957), p.Y(174), p.X(993), p.Y(243)
    if X1 > X0 and Y1 > Y0:
        pat = _stripe_pattern_gray() if alarm else _stripe_pattern()
        if (X1 - X0, Y1 - Y0) != pat.size:
            pat = pat.resize((X1 - X0, Y1 - Y0), Image.Resampling.NEAREST)
        img.paste(pat, (X0, Y0))
    if alarm:
        p._gray_override = False

    # --- caja 2: rótulo (texto real se dibuja al tamaño final) ---
    p.rect(846, 255, 995, 293, BORDER)
    p.rect(849, 258, 992, 290, BLACK)

    # --- caja 3: 外部 / EXTERNAL (atenuada, como apagada) ---
    p.rect(846, 303, 995, 377, DIM_BORDER)
    p.rect(849, 306, 992, 374, BLACK)
    X0, Y0, X1, Y1 = p.X(957), p.Y(306), p.X(993), p.Y(375)
    if X1 > X0 and Y1 > Y0:
        pat = _stripe_pattern_vivid() if alarm else _stripe_pattern_dim()
        if (X1 - X0, Y1 - Y0) != pat.size:
            pat = pat.resize((X1 - X0, Y1 - Y0), Image.Resampling.NEAREST)
        img.paste(pat, (X0, Y0))

    # --- marcadores cian 3x3 en las esquinas ---
    for mx, my in ((846, 165), (993, 165), (846, 249), (993, 249),
                   (846, 297), (993, 297), (846, 381), (993, 381)):
        p.rect(mx, my, mx + 2, my + 2, CYAN)


def _paint_buttons(p: Painter, active_mode: str = MODE_HOUR, alrm_active: bool = False) -> None:
    for b in BUTTONS:
        x0, y0, x1, y1 = b["rect"]
        ix0, iy0, ix1, iy1 = x0 + 3, y0 + 3, x1 - 3, y1 - 3
        p.rect(ix0, iy0, ix1, iy1, BLACK)
        if b["name"] == MODE_ALRM and alrm_active:
            # Verde: alarma programada y activa.
            p.rect(ix0, 426, ix1, 443, CYAN)
            p.rect(ix0, 426, ix0, 443, (86, 138, 118))
            p.rect(ix1, 426, ix1, 443, (86, 138, 118))
            p.rect(ix0, 426, ix1, 426, (110, 148, 118))
            p.rect(ix0, 443, ix1, 443, (110, 148, 118))
        elif b["name"] == active_mode:
            # Relleno rojo del modo activo con bordes ligeramente más oscuros.
            p.rect(ix0, 426, ix1, 443, RED)
            p.rect(ix0, 426, ix0, 443, (173, 14, 0))
            p.rect(ix1, 426, ix1, 443, (168, 13, 0))
            p.rect(ix0, 426, ix1, 426, (190, 8, 9))
            p.rect(ix0, 443, ix1, 443, (188, 8, 10))
        # Marco de 3 px con las esquinas recortadas (sin bloque 3x3).
        p.rect(x0 + 3, y0, x1 - 3, y0 + 2, BORDER)
        p.rect(x0 + 3, y1 - 2, x1 - 3, y1, BORDER)
        p.rect(x0, y0 + 3, x0 + 2, y1 - 3, BORDER)
        p.rect(x1 - 2, y0 + 3, x1, y1 - 3, BORDER)
        d = A.SPRITES[b["sprite"]]
        dx = d["x"]
        if b["name"] == MODE_ALRM:
            # Centrar horizontalmente midiendo la tinta visible.
            min_col = None
            max_col = None
            for row in d["rows"]:
                for c, ch in enumerate(row):
                    if ch == "#":
                        gx = d["x"] + c
                        if min_col is None or gx < min_col:
                            min_col = gx
                        if max_col is None or gx > max_col:
                            max_col = gx
            if min_col is not None and max_col is not None:
                ink_w = max_col - min_col + 1
                inner_left = x0 + 3
                inner_right = x1 - 3
                new_left = inner_left + ((inner_right - inner_left + 1) - ink_w) // 2
                dx = d["x"] + (new_left - min_col)
        p.bitmap(d["rows"], dx, d["y"], BTN_TEXT)


def _paint_marks(p: Painter) -> None:
    """Ticks y marcas decorativas (cian y negras) sobre el degradado."""
    # Ticks cian superiores (3x6) y del borde izquierdo (6x3).
    for x in (114, 126, 249, 261, 384, 396, 519, 531, 654, 666, 789, 801, 924, 936):
        p.rect(x, 21, x + 2, 26, CYAN)
    for y in (51, 144, 237, 330, 423, 516):
        p.rect(36, y, 41, y + 2, CYAN)

    # Ticks cian bajo el panel y junto a la banda inferior.
    for x, y in ((216, 381), (246, 381)):
        p.rect(x, y, x + 2, y + 5, CYAN)
    for x in (261, *BUTTON_EDGE_TICKS, 951):
        p.rect(x, 471, x + 2, 476, CYAN)
    for x in (261, 306, 435, 585, 735, 907):
        p.rect(x, 489, x + 2, 494, CYAN)

    # Marcas de "semáforo" 6x6: mitades en damero cian/negro.
    for mx, my in ((144, 453), (183, 471), (135, 480), (174, 501)):
        p.rect(mx, my, mx + 2, my + 2, MARK)
        p.rect(mx + 3, my, mx + 5, my + 2, CYAN)
        p.rect(mx, my + 3, mx + 2, my + 5, CYAN)
        p.rect(mx + 3, my + 3, mx + 5, my + 5, MARK)

    # Muescas negras superiores (3x9) y guiones del borde izquierdo (9x3).
    for x in (120, 255, 390, 525, 660, 795, 930):
        p.rect(x, 33, x + 2, 41, MARK)
    for y in (51, 144, 237, 330, 423, 516):
        p.rect(60, y, 68, y + 2, MARK)

    # Pequeños ticks negros 3x6 alrededor de la etiqueta y los botones.
    for x, y in ((210, 117), (222, 117), (390, 120), (198, 132), (408, 144),
                 (198, 165), (225, 399)):
        p.rect(x, y, x + 2, y + 5, MARK)
    # Ticks negros 3x9 (sobre etiqueta, cajas, botones y esquina inferior).
    for x, y in ((630, 141), (846, 141), (207, 201), (213, 201),
                 (276, 393), (282, 393), (939, 393), (945, 393)):
        p.rect(x, y, x + 2, y + 8, MARK)
    for x, y in ((939, 456), (945, 456)):
        p.rect(x, y, x + 2, y + 8, MARK)
    # Marcas amarillas 3x9 entre botones (separadores, según referencia).
    for x, y in ((432, 393), (438, 393), (582, 393), (588, 393), (732, 393), (738, 393)):
        p.rect(x, y, x + 2, y + 8, BORDER)
    # Marcas amarillas 3x9 adicionales (junto a las negras de extremos).
    for x, y in ((288, 393), (294, 393), (924, 393), (930, 393)):
        p.rect(x, y, x + 2, y + 8, BORDER)
    # Ticks negros 3x6 bajo cada botón, alineados con sus bordes.
    for x in BUTTON_EDGE_TICKS:
        p.rect(x, 450, x + 2, 455, MARK)

    # Escalones negros 12x6 (dos bloques de 6x3 en diagonal).
    for x, y in ((120, 453), (114, 468), (198, 486), (192, 501), (96, 525)):
        p.rect(x, y, x + 5, y + 2, MARK)
        p.rect(x + 6, y + 3, x + 11, y + 5, MARK)


def _to_dark_red_gradient(row: Image.Image) -> Image.Image:
    """Convierte una fila de degradado a tonos rojo oscuro preservando variación."""
    src = row.convert("RGB")
    w, h = src.size
    px = src.load()
    out = Image.new("RGB", (w, h))
    op = out.load()
    for x in range(w):
        for y in range(h):
            r, g, b = px[x, y]
            lum = int(round(0.2126 * r + 0.7152 * g + 0.0722 * b))
            rr = max(0, min(255, int(round(lum * 0.72))))
            gg = max(0, min(255, int(round(rr * 0.07))))
            bb = max(0, min(255, int(round(rr * 0.07))))
            op[x, y] = (rr, gg, bb)
    return out


def paint_static(img: Image.Image, ex: float, ey: float, active_mode: str = MODE_HOUR,
                  alrm_active: bool = False, alarm_visual: bool = False) -> None:
    """Pinta toda la escena estática sobre 'img' (RGB) con escala ex, ey."""
    W, H = img.size
    p = Painter(img, ex, ey, alarm_visual=alarm_visual)

    # 1) Degradado horizontal a través de la máscara de silueta.
    mask = _gradient_mask_base()
    if mask.size != (W, H):
        # LANCZOS para suavizar bordes diagonales de la silueta
        mask = mask.resize((W, H), Image.Resampling.LANCZOS)
    grow = _gradient_row(W, ex)
    if alarm_visual:
        grow = _to_dark_red_gradient(grow)
    if H != 1:
        grow = grow.resize((W, H), Image.Resampling.NEAREST)
    img.paste(grow, (0, 0), mask)

    # Re-dibujar franja diagonal inferior con bordes vectoriales lisos
    # (reemplaza los bordes escalonados de la mascara en esa zona).
    ss = 4
    # area local en coords base
    bx0, by0, bx1, by1 = 100, 385, 340, 485
    X0, Y0 = p.X(bx0), p.Y(by0)
    X1, Y1 = p.X(bx1 + 1), p.Y(by1 + 1)
    if X1 > X0 and Y1 > Y0:
        lw, lh = X1 - X0, Y1 - Y0
        m = Image.new('L', (lw * ss, lh * ss), 0)
        md = ImageDraw.Draw(m)
        # poligono de la franja: sigue L_EDGE y Q_EDGE como lineas rectas
        def bp(xb, yb):
            return ((p.X(xb) - X0) * ss, (p.Y(yb) - Y0) * ss)
        poly = [
            bp(L_EDGE(390), 390),
            bp(Q_EDGE(390), 390),
            bp(Q_EDGE(467), 467),
            bp(L_EDGE(467), 467),
        ]
        md.polygon(poly, fill=255)
        # recortar zona bajo panel/cortes para no invadir
        # corte derecho: x > 831 en 389-467
        cut1 = [bp(831, 389), bp(bx1+1, 389), bp(bx1+1, 468), bp(831, 468)]
        md.polygon(cut1, fill=0)
        # corte superior: y < 390
        cut2 = [bp(bx0, by0), bp(bx1+1, by0), bp(bx1+1, 390), bp(bx0, 390)]
        md.polygon(cut2, fill=0)
        # corte inferior: y > 467
        cut3 = [bp(bx0, 467), bp(bx1+1, 467), bp(bx1+1, by1+1), bp(bx0, by1+1)]
        md.polygon(cut3, fill=0)
        m = m.resize((lw, lh), Image.Resampling.LANCZOS)
        # pegar gradiente con esta mascara suave
        g = grow.crop((X0, Y0, X1, Y1))
        img.paste(g, (X0, Y0), m)

    # Re-dibujar brazo diagonal (corte inclinado) con bordes vectoriales lisos
    bx0, by0, bx1, by1 = 90, 435, 215, 515
    X0, Y0 = p.X(bx0), p.Y(by0)
    X1, Y1 = p.X(bx1 + 1), p.Y(by1 + 1)
    if X1 > X0 and Y1 > Y0:
        lw, lh = X1 - X0, Y1 - Y0
        m = Image.new('L', (lw * ss, lh * ss), 0)
        md = ImageDraw.Draw(m)
        def bp(xb, yb):
            return ((p.X(xb) - X0) * ss, (p.Y(yb) - Y0) * ss)
        # arm: xa = 2*(y-405), xb = 2*(y-389)
        y_top = 439
        y_bot = 507
        poly = [
            bp(2*(y_top-405), y_top),
            bp(2*(y_top-389), y_top),
            bp(2*(y_bot-389), y_bot),
            bp(2*(y_bot-405), y_bot),
        ]
        md.polygon(poly, fill=255)
        m = m.resize((lw, lh), Image.Resampling.LANCZOS)
        g = grow.crop((X0, Y0, X1, Y1))
        img.paste(g, (X0, Y0), m)

    # Suavizar hueco negro entre cuña y franja (bordes R_EDGE / L_EDGE)
    bx0, by0, bx1, by1 = 80, 385, 280, 485
    X0, Y0 = p.X(bx0), p.Y(by0)
    X1, Y1 = p.X(bx1 + 1), p.Y(by1 + 1)
    if X1 > X0 and Y1 > Y0:
        lw, lh = X1 - X0, Y1 - Y0
        m = Image.new('L', (lw * ss, lh * ss), 0)
        md = ImageDraw.Draw(m)
        def bp(xb, yb):
            return ((p.X(xb) - X0) * ss, (p.Y(yb) - Y0) * ss)
        # gap polygon (black): from R_EDGE+1 to L_EDGE-1 for y 390..467
        poly = [
            bp(R_EDGE(390) + 1, 390),
            bp(L_EDGE(390) - 1, 390),
            bp(L_EDGE(467) - 1, 467),
            bp(R_EDGE(467) + 1, 467),
        ]
        md.polygon(poly, fill=255)
        m = m.resize((lw, lh), Image.Resampling.LANCZOS)
        black = Image.new('RGB', (lw, lh), (0, 0, 0))
        img.paste(black, (X0, Y0), m)

    # Extiende la franja verde decorativa del fondo detrás de los botones
    # hasta alinearse con el borde derecho de la comilla celeste (x=953).
    _strip_x1 = 953
    _grow = _gradient_row(_strip_x1 + 1, 1.0)
    if alarm_visual:
        _grow = _to_dark_red_gradient(_grow)
    _gpx = _grow.load()
    for _sy0, _sy1 in ((390, 467),):
        for _sx in range(831, _strip_x1 + 1):
            p.rect(_sx, _sy0, _sx, _sy1, _gpx[_sx, 0])

    # 2) Flecos oscuros de bordes (esquina superior izquierda, columna 56).
    p.rect(56, 33, 56, 569, (34, 0, 0))
    p.rect(60, 29, 1013, 29, (21, 0, 0))
    p.rect(57, 30, 59, 32, (26, 3, 1))
    p.rect(1014, 57, 1016, 467, (50, 82, 68))

    # 3) Riel izquierdo.
    _paint_rail(p)

    # 4) Panel principal, cajas de información y botones.
    _paint_panel(p)
    _paint_info_boxes(img, p)
    _paint_buttons(p, active_mode, alrm_active)

    # 5) Los textos de etiquetas se dibujan como texto real al tamaño final
    #    de la ventana (ver _draw_real_labels), no como bitmaps escalados.

    # 6) Ticks, marcas y escalones decorativos.
    _paint_marks(p)


# --------------------------------------------------------------------------
# Capa dinámica: dígitos del reloj (7 segmentos) y dos puntos
# --------------------------------------------------------------------------

def display_hour(hour: int, hour12: bool) -> tuple[int, str]:
    """Hora mostrada (0-23 en 24h; 1-12 en 12h) y sufijo AM/PM o cadena vacía."""
    if not hour12:
        return hour, ""
    return (hour % 12 or 12), ("AM" if hour < 12 else "PM")


def _paint_big_digits(p: Painter, digits: str) -> None:
    for k, ch in enumerate(digits):
        cx = A.BIG_ORIGINS[k]
        cy = A.BIG_TOP
        for seg in DIGIT_SEGMENTS[ch]:
            d = A.BIG_SEGMENTS[seg]
            p.hex_segment(d["rows"], cx + d["x"], cy + d["y"], INK)
    # Puntos separadores: iguales entre si y de bordes rectos.
    for name in ("big_top", "big_bottom"):
        d = A.COLON_DOTS[name]
        p.rect(d["x"], d["y"], d["x"] + 7, d["y"] + 9, INK)


def _paint_small_digits(p: Painter, digits: str, suffix: str = "") -> None:
    for k, ch in enumerate(digits):
        cx = A.SMALL_ORIGINS[k]
        cy = A.SMALL_TOP
        for seg in DIGIT_SEGMENTS[ch]:
            d = A.SMALL_SEGMENTS[seg]
            p.hex_segment(d["rows"], cx + d["x"], cy + d["y"], INK)
    for name in ("small_top", "small_bottom"):
        d = A.COLON_DOTS[name]
        p.rect(d["x"], d["y"], d["x"] + 9, d["y"] + 9, INK)
    if suffix:
        d = A.SPRITES["ampm_am" if suffix == "AM" else "ampm_pm"]
        p.bitmap(d["rows"], d["x"], d["y"], UI_TEXT)


def paint_overlay(
    img: Image.Image, ex: float, ey: float, ox: int, oy: int,
    hh: int, mm: int, ss: int, hour12: bool = False,
    alarm_visual: bool = False,
) -> None:
    """Capa completa: HH:MM grandes, ss pequeños y, en 12h, AM/PM."""
    p = Painter(img, ex, ey, ox, oy, alarm_visual=alarm_visual)
    shown_hh, suffix = display_hour(hh, hour12)
    _paint_big_digits(p, f"{shown_hh:02d}{mm:02d}")
    _paint_small_digits(p, f"{ss:02d}", suffix)


def paint_big_layer(
    img: Image.Image, ex: float, ey: float, ox: int, oy: int, digits: str,
    alarm_visual: bool = False,
) -> None:
    """Capa grande: cuatro dígitos (HHMM o MMSS) y sus dos puntos."""
    _paint_big_digits(Painter(img, ex, ey, ox, oy, alarm_visual=alarm_visual), digits)


def paint_small_layer(
    img: Image.Image, ex: float, ey: float, ox: int, oy: int,
    digits: str, suffix: str = "",
    alarm_visual: bool = False,
) -> None:
    """Capa pequeña: dos dígitos (ss o centésimas), dos puntos y AM/PM."""
    _paint_small_digits(Painter(img, ex, ey, ox, oy, alarm_visual=alarm_visual), digits, suffix)


# --------------------------------------------------------------------------
# Renderizado a tamaño arbitrario (con supermuestreo para escalas no enteras)
# --------------------------------------------------------------------------

def choose_supersample(W: int, H: int) -> int:
    """q=1 (píxel art nítido) en escalas enteras; q=2 para escalas fraccionarias."""
    if W <= 0 or H <= 0:
        return 1
    scale = min(W / FULL_W, H / FULL_H)
    nearest = max(1, round(scale))
    if scale >= 0.99 and abs(scale - nearest) <= 0.02:
        return 1
    if W * H * 4 > 22_000_000:  # ventanas muy grandes: evitar intermedios enormes
        return 1
    return 2


def _downsample_overlay(ov: Image.Image, final_w: int, final_h: int) -> Image.Image:
    if ov.size == (final_w, final_h):
        return ov
    # 'RGBa' = RGBA premultiplicado: evita halos oscuros al reescalar.
    return ov.convert("RGBa").resize((final_w, final_h), Image.Resampling.LANCZOS).convert("RGBA")


def _fit_size(W: int, H: int) -> tuple[int, int, int, int]:
    """Tamaño escalado 1056:570 que cabe en W x H y su offset de centrado."""
    s = min(W / FULL_W, H / FULL_H)
    Wf = max(1, min(W, int(round(FULL_W * s))))
    Hf = max(1, min(H, int(round(FULL_H * s))))
    return Wf, Hf, (W - Wf) // 2, (H - Hf) // 2


def _draw_real_labels(img: Image.Image, W: int, H: int, alarm_visual: bool = False) -> None:
    """Dibuja etiquetas como rótulos: texto real ajustado a su rectángulo."""
    Wf, Hf, ox, oy = _fit_size(W, H)
    s = Wf / FULL_W

    def _tc(normal: tuple[int, int, int], is_internal: bool = False) -> tuple[int, int, int]:
        if not alarm_visual:
            return normal
        return ALARM_INTERNAL_GRAY if is_internal else VIVID_RED

    def fit_rect(x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
        fx0, fy0 = ox + x0 * s, oy + y0 * s
        fx1, fy1 = ox + x1 * s, oy + y1 * s
        m = max(1.0, s * 1.0)  # margen parejo
        return fx0 + m, fy0 + m, fx1 - m, fy1 - m

    def _render_glyph(text: str, kind: str, color: tuple[int, int, int], rect: tuple[float, float, float, float],
                      force_sx: float | None = None, force_sy: float | None = None) -> tuple[float, float] | None:
        ix0, iy0, ix1, iy1 = rect
        tw = max(1.0, ix1 - ix0)
        th = max(1.0, iy1 - iy0)
        font_size = max(8, int(round(th * 1.35)))
        font = _label_font(font_size, kind)
        dummy = Image.new("L", (1, 1), 0)
        dd = ImageDraw.Draw(dummy)
        bb = dd.textbbox((0, 0), text, font=font)
        bw, bh = max(1, bb[2] - bb[0]), max(1, bb[3] - bb[1])
        pad = 4
        tmp = Image.new("RGBA", (bw + pad * 2, bh + pad * 2), (0, 0, 0, 0))
        td = ImageDraw.Draw(tmp)
        td.text((pad - bb[0], pad - bb[1]), text, font=font, fill=color + (255,))
        bbox = tmp.getbbox()
        if bbox is None:
            return None
        ink = tmp.crop(bbox)
        iw, ih = ink.size
        sx = (tw / iw) if force_sx is None else force_sx
        sy = (th / ih) if force_sy is None else force_sy
        nw = max(1, int(round(iw * sx)))
        nh = max(1, int(round(ih * sy)))
        ink = ink.resize((nw, nh), Image.Resampling.LANCZOS)
        px = int(round(ix0 + (tw - nw) / 2))
        py = int(round(iy0 + (th - nh) / 2))
        img.paste(ink, (px, py), ink)
        return sx, sy

    def _measure(text: str, kind: str, rect: tuple[float, float, float, float]) -> tuple[float, float] | None:
        ix0, iy0, ix1, iy1 = rect
        tw = max(1.0, ix1 - ix0)
        th = max(1.0, iy1 - iy0)
        font_size = max(8, int(round(th * 1.35)))
        font = _label_font(font_size, kind)
        dummy = Image.new("L", (1, 1), 0)
        dd = ImageDraw.Draw(dummy)
        bb = dd.textbbox((0, 0), text, font=font)
        bw, bh = max(1, bb[2] - bb[0]), max(1, bb[3] - bb[1])
        pad = 4
        tmp = Image.new("RGBA", (bw + pad * 2, bh + pad * 2), (0, 0, 0, 0))
        td = ImageDraw.Draw(tmp)
        td.text((pad - bb[0], pad - bb[1]), text, font=font, fill=(255, 255, 255, 255))
        bbox = tmp.getbbox()
        if bbox is None:
            return None
        iw, ih = bbox[2] - bbox[0], bbox[3] - bbox[1]
        return tw / iw, th / ih

    def render_group(items: list[tuple[float, float, float, float, str, str, tuple[int, int, int]]]) -> None:
        # items: (x0,y0,x1,y1,text,kind,color) - misma condensación y peso
        rects = [fit_rect(it[0], it[1], it[2], it[3]) for it in items]
        scales = []
        for rect, it in zip(rects, items):
            sc = _measure(it[4], it[5], rect)
            if sc:
                scales.append(sc)
        if not scales:
            return
        sx = min(sc[0] for sc in scales)
        sy = min(sc[1] for sc in scales)
        for rect, it in zip(rects, items):
            _render_glyph(it[4], it[5], it[6], rect, force_sx=sx, force_sy=sy)

    # 1) 活動限界まで
    _render_glyph("活動限界まで", "jp", _tc(INK), fit_rect(228, 135, 389, 173))
    # 2) あと (sin estirarlo a lo ancho de más: proporción natural, alineado a la izquierda)
    r = fit_rect(228, 180, 257, 202)
    sc = _measure("あと", "jp", r)
    if sc:
        ix0, iy0, ix1, iy1 = r
        tw = max(1.0, ix1 - ix0)
        th = max(1.0, iy1 - iy0)
        font_size = max(8, int(round(th * 1.35)))
        font = _label_font(font_size, "jp")
        dummy = Image.new("L", (1, 1), 0)
        dd = ImageDraw.Draw(dummy)
        bb = dd.textbbox((0, 0), "あと", font=font)
        bw, bh = max(1, bb[2] - bb[0]), max(1, bb[3] - bb[1])
        pad = 4
        tmp = Image.new("RGBA", (bw + pad * 2, bh + pad * 2), (0, 0, 0, 0))
        td = ImageDraw.Draw(tmp)
        td.text((pad - bb[0], pad - bb[1]), "あと", font=font, fill=_tc(UI_TEXT) + (255,))
        bbox = tmp.getbbox()
        if bbox:
            ink = tmp.crop(bbox)
            iw, ih = ink.size
            sy = th / ih
            sx = sy  # no estirar a lo ancho
            nw = max(1, int(round(iw * sx)))
            nh = max(1, int(round(ih * sy)))
            ink = ink.resize((nw, nh), Image.Resampling.LANCZOS)
            px = int(round(ix0))
            py = int(round(iy0 + (th - nh) / 2))
            img.paste(ink, (px, py), ink)

    # 3) ACTIVE TIME REMAINING:
    _render_glyph("ACTIVE TIME REMAINING:", "en", _tc(UI_TEXT), fit_rect(420, 156, 713, 173))

    # 4) 内部 / 外部 (misma columna/rol => misma condensación y peso)
    render_group([
        (855, 177, 950, 215, "内部", "jp", _tc(INK, is_internal=True)),
        (855, 309, 950, 347, "外部", "jp", _tc(DIM_INK)),
    ])
    # 5) INTERNAL / EXTERNAL (misma columna/rol => misma condensación y peso)
    render_group([
        (855, 219, 953, 239, "INTERNAL", "en", _tc(UI_TEXT, is_internal=True)),
        (855, 351, 953, 371, "EXTERNAL", "en", _tc(DIM_UI)),
    ])

    # 6) 主電源供給システム
    _render_glyph("主電源供給システム", "jp", _tc(UI_TEXT), fit_rect(852, 261, 989, 277))
    # 7) MAIN ENERGY SUPPLY SYSTEM
    _render_glyph("MAIN ENERGY SUPPLY SYSTEM", "en", _tc(UI_TEXT), fit_rect(852, 280, 989, 288))


def _smooth_45deg_edges(img: Image.Image, W: int, H: int) -> None:
    """Suaviza bordes diagonales 45deg especificos del lado izquierdo."""
    Wf, Hf, ox, oy = _fit_size(W, H)
    s = Wf / FULL_W
    if s <= 0:
        return
    px = img.load()
    edges = [
        (389, 467, -287),  # R_EDGE diagonal
        (390, 467, -131),  # L_EDGE diagonal
        (390, 467, -56),   # Q_EDGE diagonal superior
        (468, 479, -57),   # Q_EDGE diagonal inferior
    ]
    for y0, y1, k in edges:
        for by in range(y0, y1 + 1):
            bx_edge = by + k
            x_ideal = ox + bx_edge * s
            xi = int(math.floor(x_ideal))
            frac = x_ideal - xi
            if not (0.05 < frac < 0.95):
                continue
            for yy in (int(round(oy + by * s)), int(round(oy + (by + 1) * s)) - 1):
                if yy < 0 or yy >= H:
                    continue
                for xx in (xi, xi + 1):
                    if xx < 0 or xx >= W:
                        continue
                    other = xi + 1 if xx == xi else xi
                    if other < 0 or other >= W:
                        continue
                    a = px[xx, yy]
                    b = px[other, yy]
                    if abs(int(a[0]) - int(b[0])) + abs(int(a[1]) - int(b[1])) + abs(int(a[2]) - int(b[2])) > 40:
                        t = frac if xx == xi + 1 else (1.0 - frac)
                        nr = int(round(a[0] * (1 - 0.35 * t) + b[0] * (0.35 * t)))
                        ng = int(round(a[1] * (1 - 0.35 * t) + b[1] * (0.35 * t)))
                        nb = int(round(a[2] * (1 - 0.35 * t) + b[2] * (0.35 * t)))
                        px[xx, yy] = (nr, ng, nb)


def _base_layer(W: int, H: int, active_mode: str = MODE_HOUR,
                 alrm_active: bool = False, alarm_visual: bool = False) -> Image.Image:
    """Escena estática completa (con barras negras) como RGB de W x H píxeles."""
    Wf, Hf, ox, oy = _fit_size(W, H)
    q = choose_supersample(W, H)
    exq, eyq = Wf * q / FULL_W, Hf * q / FULL_H
    scene = Image.new("RGB", (Wf * q, Hf * q), BLACK)
    paint_static(scene, exq, eyq, active_mode, alrm_active, alarm_visual=alarm_visual)
    if q == 1:
        canvas = Image.new("RGB", (W, H), BLACK)
        canvas.paste(scene, (ox, oy))
        _draw_real_labels(canvas, W, H, alarm_visual=alarm_visual)
        return canvas
    big = Image.new("RGB", (W * q, H * q), BLACK)
    big.paste(scene, (ox * q, oy * q))
    out = big.resize((W, H), Image.Resampling.LANCZOS)
    _draw_real_labels(out, W, H, alarm_visual=alarm_visual)
    return out


def _region_image(
    W: int, H: int, box: tuple[int, int, int, int], paint_fn
) -> tuple[Image.Image, int, int]:
    """Imagen RGBA recortada a la región base box y su (px, py) en la ventana."""
    Wf, Hf, ox, oy = _fit_size(W, H)
    q = choose_supersample(W, H)
    ex, ey = Wf / FULL_W, Hf / FULL_H
    exq, eyq = ex * q, ey * q
    x0q, y0q = int(round(box[0] * exq)), int(round(box[1] * eyq))
    x1q, y1q = int(round(box[2] * exq)), int(round(box[3] * eyq))
    ov = Image.new("RGBA", (max(1, x1q - x0q), max(1, y1q - y0q)), (0, 0, 0, 0))
    paint_fn(ov, exq, eyq, x0q, y0q)
    if q > 1:
        fx0, fy0 = int(round(box[0] * ex)), int(round(box[1] * ey))
        fx1, fy1 = int(round(box[2] * ex)), int(round(box[3] * ey))
        ov = _downsample_overlay(ov, max(1, fx1 - fx0), max(1, fy1 - fy0))
        px, py = ox + fx0, oy + fy0
    else:
        px, py = ox + x0q, oy + y0q
    return ov, px, py


def _region_png(
    W: int, H: int, box: tuple[int, int, int, int], paint_fn
) -> tuple[bytes, int, int]:
    crop, px, py = _region_image(W, H, box, paint_fn)
    return _png_bytes(crop), px, py


def _region_layer(
    W: int, H: int, box: tuple[int, int, int, int], paint_fn
) -> Image.Image:
    """Capa RGBA transparente de W x H pintada solo en la región base box."""
    crop, px, py = _region_image(W, H, box, paint_fn)
    full = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    full.paste(crop, (px, py))
    return full


def _overlay_layer(
    W: int, H: int, hh: int, mm: int, ss: int, hour12: bool = False,
    alarm_visual: bool = False,
) -> Image.Image:
    """Capa RGBA transparente de W x H con dígitos, dos puntos y AM/PM."""
    return _region_layer(
        W, H, OV_BOX,
        lambda img, ex, ey, ox, oy: paint_overlay(
            img, ex, ey, ox, oy, hh, mm, ss, hour12, alarm_visual=alarm_visual
        ),
    )


def _big_layer_png(W: int, H: int, digits: str, alarm_visual: bool = False) -> tuple[bytes, int, int]:
    """PNG recortado de la capa dinámica grande (cuatro dígitos + dos puntos)."""
    return _region_png(
        W, H, OV_BIG_BOX,
        lambda im, ex, ey, ox, oy: paint_big_layer(im, ex, ey, ox, oy, digits, alarm_visual=alarm_visual),
    )


def _small_layer_png(
    W: int, H: int, digits: str, suffix: str = "", alarm_visual: bool = False
) -> tuple[bytes, int, int]:
    """PNG recortado de la capa dinámica pequeña (dos dígitos, dos puntos y AM/PM)."""
    return _region_png(
        W, H, OV_SMALL_BOX,
        lambda im, ex, ey, ox, oy: paint_small_layer(
            im, ex, ey, ox, oy, digits, suffix, alarm_visual=alarm_visual
        ),
    )


def compose_image(
    W: int, H: int, hh: int, mm: int, ss: int, hour12: bool = False,
    *, active_mode: str = MODE_HOUR, alrm_active: bool = False,
) -> Image.Image:
    """Escena completa (fondo + dígitos) en un lienzo W x H con barras negras."""
    base = _base_layer(W, H, active_mode, alrm_active)
    ov = _overlay_layer(W, H, hh, mm, ss, hour12)
    base.paste(ov, (0, 0), ov)
    return base


def compose_chro_image(
    W: int, H: int, minutes: int, seconds: int, centis: int,
    *, active_mode: str = MODE_CHRO, alrm_active: bool = False,
) -> Image.Image:
    """Escena completa del cronómetro: MM:SS grande y centésimas pequeñas."""
    mm = f"{minutes % 100:02d}"
    ss = f"{seconds % 60:02d}"
    cc = f"{centis % 100:02d}"
    base = _base_layer(W, H, active_mode, alrm_active)
    big = _region_layer(
        W, H, OV_BIG_BOX,
        lambda im, ex, ey, ox, oy: paint_big_layer(im, ex, ey, ox, oy, mm + ss),
    )
    small = _region_layer(
        W, H, OV_SMALL_BOX,
        lambda im, ex, ey, ox, oy: paint_small_layer(im, ex, ey, ox, oy, cc),
    )
    base.paste(big, (0, 0), big)
    base.paste(small, (0, 0), small)
    return base


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()


# --------------------------------------------------------------------------
# Protocolo de gráficos de kitty (subconjunto portable)
# --------------------------------------------------------------------------

CHUNK_B64 = 4096  # múltiplo de 4; trozo máximo de datos base64 por secuencia


def kitty_transmit_display(
    image_id: int, placement_id: int, png: bytes, keys_extra: str = ""
) -> str:
    """Codifica una imagen PNG como a=T (transmitir y mostrar) troceada."""
    b64 = base64.b64encode(png).decode("ascii")
    chunks = [b64[i:i + CHUNK_B64] for i in range(0, len(b64), CHUNK_B64)] or [""]
    base_keys = f"a=T,f=100,i={image_id},p={placement_id},C=1,q=2{keys_extra}"
    parts: list[str] = []
    last_idx = len(chunks) - 1
    for i, ch in enumerate(chunks):
        last = i == last_idx
        if i == 0:
            meta = f"{base_keys},m={0 if last else 1}"
        else:
            meta = f"m={0 if last else 1}"
        parts.append(f"\x1b_G{meta};{ch}\x1b\\")
    return "".join(parts)


def kitty_delete_image(image_id: int) -> str:
    """Borra colocaciones y datos de una imagen (d=I)."""
    return f"\x1b_Ga=d,d=I,i={image_id},q=2\x1b\\"


def kitty_delete_placement(image_id: int) -> str:
    """Borra colocación de una imagen manteniendo sus datos (d=i)."""
    return f"\x1b_Ga=d,d=i,i={image_id},q=2\x1b\\"


def kitty_delete_all_placements() -> str:
    return "\x1b_Ga=d,d=A,q=2\x1b\\"


def cup(row: int, col: int) -> str:
    """Cursor a fila/columna 1-based."""
    return f"\x1b[{max(1, row)};{max(1, col)}H"


# --------------------------------------------------------------------------
# Terminal: modo raw, tamaño, detección y geometría
# --------------------------------------------------------------------------

class TTY:
    def __init__(self) -> None:
        self.in_fd = sys.stdin.fileno()
        self.out = sys.stdout.buffer
        self.orig_attrs = termios.tcgetattr(self.in_fd)
        self.active = False

    def enter(self) -> None:
        raw = termios.tcgetattr(self.in_fd)
        raw[0] &= ~(termios.IXON | termios.ICRNL | termios.BRKINT | termios.INPCK
                    | termios.ISTRIP | termios.INLCR | termios.IGNCR)
        raw[1] &= ~termios.OPOST
        raw[2] &= ~(termios.CSIZE | termios.PARENB)
        raw[2] |= termios.CS8
        raw[3] &= ~(termios.ECHO | termios.ICANON | termios.IEXTEN | termios.ISIG)
        raw[6][termios.VMIN] = 0
        raw[6][termios.VTIME] = 0
        termios.tcsetattr(self.in_fd, termios.TCSANOW, raw)
        self.active = True
        self.write("\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[0m\x1b[2J\x1b[H")

    def leave(self, clear_graphics: bool = True) -> None:
        try:
            seq = ""
            if clear_graphics:
                seq += kitty_delete_all_placements()
            seq += "\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l"
            self.write(seq)
        except Exception:
            pass
        try:
            termios.tcsetattr(self.in_fd, termios.TCSANOW, self.orig_attrs)
        except Exception:
            pass
        self.active = False

    def write(self, data: str | bytes) -> None:
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.out.write(data)
        self.out.flush()

    def read(self, timeout: float) -> bytes:
        if timeout is None or timeout < 0:
            timeout = 0.0
        try:
            r, _, _ = select.select([self.in_fd], [], [], timeout)
        except (InterruptedError, OSError):
            return b""
        if not r:
            return b""
        try:
            return os.read(self.in_fd, 65536)
        except (BlockingIOError, InterruptedError, OSError):
            return b""

    def drain(self, quiet: float = 0.04, limit: float = 0.4) -> None:
        deadline = time.monotonic() + limit
        last = time.monotonic()
        while time.monotonic() < deadline:
            chunk = self.read(quiet)
            if chunk:
                last = time.monotonic()
            elif time.monotonic() - last >= quiet:
                break


_GRAPHICS_REPLY_RE = re.compile(rb"\x1b_G[0-9A-Za-z=,_\-]*;([A-Za-z0-9:._\-]+)")
_DA1_REPLY_RE = re.compile(rb"\x1b\[\?[0-9;]*c")


def detect_protocol(tty: TTY, requested: str = "auto") -> str:
    """Devuelve 'kitty' o 'text'. En 'auto' pregunta al terminal y usa heurísticas."""
    req = (requested or "auto").lower()
    if req in ("kitty", "text"):
        return req

    env = os.environ
    hints = ("KITTY_WINDOW_ID", "GHOSTTY_RESOURCES_DIR", "WEZTERM_PANE",
             "KONSOLE_VERSION", "ITERM_SESSION_ID")
    env_hint = any(env.get(k) for k in hints)
    term_name = (env.get("TERM", "") + " " + env.get("TERM_PROGRAM", "")).lower()
    term_hint = any(h in term_name for h in ("kitty", "ghostty", "wezterm", "konsole"))

    # Consulta de soporte de gráficos + DA1 (para distinguir "sin respuesta").
    tty.write("\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\\x1b[c")
    buf = b""
    saw_ok = False
    saw_err = False
    saw_da1 = False
    start = time.monotonic()
    deadline = start + 0.5
    grace_end: float | None = None
    while True:
        now = time.monotonic()
        if now >= deadline:
            break
        if grace_end is not None and now >= grace_end:
            break
        chunk = tty.read(min(0.05, deadline - now))
        if chunk:
            buf += chunk
            for m in _GRAPHICS_REPLY_RE.finditer(buf):
                if m.group(1) == b"OK":
                    saw_ok = True
                else:
                    saw_err = True
            if _DA1_REPLY_RE.search(buf):
                saw_da1 = True
            if saw_ok:
                break
            if (saw_da1 or saw_err) and grace_end is None:
                grace_end = min(deadline, now + 0.08)
        elif (saw_da1 or saw_err) and grace_end is None:
            grace_end = min(deadline, now + 0.05)
    tty.drain(0.03, 0.25)

    if saw_ok:
        return "kitty"
    # El terminal contestó (DA1 o error explícito) pero no confirmó gráficos:
    # se usa el modo texto aunque haya variables de entorno heredadas.
    if saw_err or saw_da1:
        return "text"
    # Sin respuesta alguna: heurística por entorno (p. ej. kitty sin respuestas).
    if env_hint or term_hint:
        return "kitty"
    return "text"


def _winsize(fd: int) -> tuple[int, int, int, int]:
    """(cols, rows, xpixel, ypixel) vía TIOCGWINSZ; ceros si no está disponible."""
    try:
        data = fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8)
        rows, cols, xp, yp = struct.unpack("HHHH", data)
        return cols, rows, xp, yp
    except Exception:
        return 0, 0, 0, 0


def _query_pixel_geometry(tty: TTY) -> tuple[tuple[int, int] | None, tuple[int, int] | None, tuple[int, int] | None]:
    """Pregunta CSI 14t/16t/18t: (ventana px ancho,alto), (celda px), (cols,rows)."""
    tty.write("\x1b[14t\x1b[16t\x1b[18t")
    buf = b""
    deadline = time.monotonic() + 0.35
    pix = cell = grid = None
    while time.monotonic() < deadline:
        chunk = tty.read(min(0.05, max(0.0, deadline - time.monotonic())))
        if chunk:
            buf += chunk
            for m in re.finditer(rb"\x1b\[(\d+);(\d+);(\d+)t", buf):
                code, a, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
                if code == 4:      # CSI 4 ; alto ; ancho t
                    pix = (b, a)
                elif code == 6:    # CSI 6 ; alto ; ancho t
                    cell = (b, a)
                elif code == 8:    # CSI 8 ; filas ; columnas t
                    grid = (b, a)
            if pix is not None and cell is not None and grid is not None:
                break
        elif pix is not None or cell is not None or grid is not None:
            break
    for m in re.finditer(rb"\x1b\[(\d+);(\d+);(\d+)t", buf):
        code, a, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if code == 4 and pix is None:
            pix = (b, a)
        elif code == 6 and cell is None:
            cell = (b, a)
        elif code == 8 and grid is None:
            grid = (b, a)
    return pix, cell, grid


class Geometry:
    def __init__(self, cols: int, rows: int, xpix: int, ypix: int, cell_w: float, cell_h: float):
        self.cols = max(1, cols)
        self.rows = max(1, rows)
        self.xpix = max(1, xpix)
        self.ypix = max(1, ypix)
        self.cell_w = max(1.0, cell_w)
        self.cell_h = max(1.0, cell_h)


def get_geometry(tty: TTY) -> Geometry:
    """Tamaño de la ventana en celdas y píxeles, con consultas de respaldo."""
    cols, rows, xp, yp = _winsize(tty.in_fd)
    cell = None
    if xp == 0 or yp == 0 or cols == 0 or rows == 0:
        pix, cell, grid = _query_pixel_geometry(tty)
        if (cols == 0 or rows == 0) and grid is not None:
            cols, rows = grid
        if xp == 0 or yp == 0:
            if pix is not None:
                xp, yp = pix
            elif cell is not None and cols > 0 and rows > 0:
                xp, yp = cell[0] * cols, cell[1] * rows
    if cols <= 0:
        cols = max(1, xp // (cell[0] if cell and cell[0] > 0 else 8)) if xp > 0 else 80
    if rows <= 0:
        rows = max(1, yp // (cell[1] if cell and cell[1] > 0 else 16)) if yp > 0 else 24
    if xp <= 0 or yp <= 0:
        cw0 = cell[0] if cell and cell[0] > 0 else 8
        ch0 = cell[1] if cell and cell[1] > 0 else 16
        if xp <= 0:
            xp = cols * cw0
        if yp <= 0:
            yp = rows * ch0
    # Tamaño real de celda para posicionar colocaciones.
    if cell is not None and cell[0] > 0 and cell[1] > 0 and not (xp or yp):
        cw, ch = float(cell[0]), float(cell[1])
    else:
        cw, ch = xp / cols, yp / rows
    return Geometry(cols, rows, xp, yp, cw, ch)



# --------------------------------------------------------------------------
# Aplicación: reloj gráfico (kitty) y modo texto de respaldo
# --------------------------------------------------------------------------

class ClockApp:
    BASE_ID = 10
    BIG_IDS = (11, 12)
    SMALL_IDS = (13, 14)
    CHRO_WRAP_CENTIS = 100 * 60 * 100  # 100 min en centésimas (00:00.00..99:59.99)

    def __init__(self, tty: TTY, protocol: str, hour12: bool | None = None):
        self.tty = tty
        self.protocol = protocol
        self.running = True
        self._resize = False
        self._force_full = False
        self.geo: Geometry | None = None
        self.dims = (0, 0)          # tamaño en píxeles de la última escena dibujada
        self.big_id: int | None = None
        self.small_id: int | None = None
        self.ov_z = 1
        self.last_hms: tuple[int, int, int] | None = None
        self.last_big: str | None = None
        self.last_small: str | None = None
        self._small_cache_dims: tuple[int, int] | None = None
        self._small_png_cache: dict[tuple[str, str], bytes] = {}
        self._text_reason: str | None = None
        self._help_open = False
        self._help_drawn = False
        # Los modos son excluyentes; al abrir siempre está activo HOUR.
        self.mode = MODE_HOUR
        self._chro_acc_ns = 0
        self._chro_start_ns: int | None = None
        self._chro_running = False
        self.hour12 = (
            load_hour_format() == HOUR_FORMAT_12 if hour12 is None else bool(hour12)
        )
        # Temporizador (cuenta regresiva) del modo TEMP.
        self._temp_total_cs = 0
        self._temp_target_cs: int | None = None
        self._temp_start_ns: int | None = None
        self._temp_running = False
        self._temp_zero_active = False
        self._temp_blink_on = True
        # Alarma (modo ALRM).
        self._alarm_hour: int | None = None
        self._alarm_minute: int | None = None
        self._alarm_config: tuple[int, int] | None = None
        self._alarm_confirmed: bool = False
        self._alarm_triggered: bool = False
        self._alarm_sounding: bool = False
        self._alarm_flash_on: bool = False
        # WezTerm: evitar reenvíos pesados (solo cuando se detecte WezTerm)
        self._wz_base_png: bytes | None = None
        self._wz_alarm_base_png: bytes | None = None
        self._wz_base_key: tuple | None = None
        self._wz_base_sent: bool = False
        self._wz_alarm_base_sent: bool = False
        self._wz_active_base: str | None = None
        self._wz_need_base: bool = True
        self._wz_button_patch_id: int = 30
        self._wz_alarm_base_id: int = 20
        # Cachés de render (kitty y wezterm)
        self._base_png_cache: dict[tuple, bytes] = {}
        self._base_cache_dims: tuple[int, int] | None = None
        self._digit_img_cache: dict[tuple, tuple[bytes, int, int]] = {}
        self._digit_img_cache_dims: tuple[int, int] | None = None
        # IDs fijos para dígitos/slots (protocolo kitty: transmitir una vez, colocar por id)
        self._slot_prev: dict[str, int | None] = {}
        self._transmitted_ids: set[int] = set()
        self._base_id_map: dict[tuple, int] = {}

    @property
    def hour_format(self) -> str:
        return HOUR_FORMAT_12 if self.hour12 else HOUR_FORMAT_24

    @property
    def chro_running(self) -> bool:
        return self._chro_running

    def toggle_hour_format(self) -> None:
        """Alterna 24h/12h, guarda la preferencia y registra el cambio."""
        self.hour12 = not self.hour12
        save_hour_format(self.hour_format)
        self._debug_log(f"format {self.hour_format}")

    # -- cronómetro --------------------------------------------------------
    def _reset_chro(self) -> None:
        self._chro_acc_ns = 0
        self._chro_start_ns = None
        self._chro_running = False

    def chro_elapsed_ns(self) -> int:
        ns = self._chro_acc_ns
        if self._chro_running and self._chro_start_ns is not None:
            ns += max(0, time.monotonic_ns() - self._chro_start_ns)
        return ns

    def chro_centis(self) -> int:
        """Centésimas mostradas (0..599999); a los 100 min vuelve a 00:00.00."""
        return (self.chro_elapsed_ns() // 10_000_000) % self.CHRO_WRAP_CENTIS

    def toggle_stopwatch(self) -> None:
        if self._chro_running:
            self._chro_acc_ns = self.chro_elapsed_ns()
            self._chro_start_ns = None
            self._chro_running = False
        else:
            self._chro_start_ns = time.monotonic_ns()
            self._chro_running = True
        self._debug_log(
            f"chro {'run' if self._chro_running else 'pause'} "
            f"cs={self.chro_centis():02d}"
        )

    # -- temporizador (cuenta regresiva) ------------------------------------
    def _reset_temp(self) -> None:
        self._temp_total_cs = 0
        self._temp_target_cs = None
        self._temp_start_ns = None
        self._temp_running = False
        self._temp_zero_active = False
        self._temp_blink_on = True

    def _temp_set_total(self, total_cs: int) -> None:
        prev = self._temp_total_cs
        total_cs = max(0, min(MAX_TEMP_CS, int(total_cs)))
        self._temp_total_cs = total_cs
        if prev > 0 and total_cs == 0:
            # Llegó a cero desde un valor positivo: modo cero (pitido).
            self._temp_zero_active = True
        elif total_cs > 0:
            self._temp_zero_active = False

    def _temp_adjust(self, seconds: int) -> None:
        self._temp_set_total(self._temp_total_cs + seconds * 100)

    def _temp_sync(self) -> None:
        if not (self._temp_running and self._temp_target_cs is not None):
            return
        start = self._temp_start_ns or 0
        elapsed = max(0, time.monotonic_ns() - start)
        new_total = max(0, self._temp_target_cs - (elapsed // 10_000_000))
        if new_total < self._temp_total_cs:
            self._temp_total_cs = new_total
            if new_total == 0:
                self._temp_zero_active = True
                self._temp_running = False
                self._temp_target_cs = None
                self._temp_start_ns = None

    def _temp_display(self) -> tuple[str, str, str]:
        total = self._temp_total_cs
        secs = total // 100
        if secs < 3600:
            m, s = divmod(secs, 60)
            big = f"{m:02d}{s:02d}"
            small = f"{total % 100:02d}"
        else:
            h, rem = divmod(secs, 3600)
            m, s = divmod(rem, 60)
            big = f"{h:02d}{m:02d}"
            small = f"{s:02d}"
        return big, small, ""

    def toggle_temp(self) -> None:
        if self.mode != MODE_TEMP:
            return
        if self._temp_total_cs == 0 and not self._temp_running:
            # En cero: la barra alterna el estado de pitido/parpadeo.
            if self._temp_zero_active:
                # Pulsar la barra en cero: se para el pitido/parpadeo.
                self._temp_zero_active = False
                self._alarm_flash_on = False
                self._force_full = True
            else:
                # Activar el estado de cero: parpadeo y pitido repetido.
                self._temp_zero_active = True
            return
        if self._temp_running:
            self._temp_target_cs = None
            self._temp_start_ns = None
            self._temp_running = False
        else:
            self._temp_target_cs = self._temp_total_cs
            self._temp_start_ns = time.monotonic_ns()
            self._temp_running = True

    # -- alarma (modo ALRM) -------------------------------------------------
    def _reset_alarm(self) -> None:
        self._alarm_hour = 0
        self._alarm_minute = 0
        self._alarm_config: tuple[int, int] | None = None
        self._alarm_confirmed = False
        self._alarm_triggered = False
        self._alarm_sounding = False

    def _alarm_display(self) -> tuple[str, str, str]:
        hh = self._alarm_hour if self._alarm_hour is not None else 0
        mm = self._alarm_minute if self._alarm_minute is not None else 0
        return f"{hh:02d}{mm:02d}", "00", ""

    def toggle_alarm(self) -> None:
        if self.mode != MODE_ALRM:
            return
        if not self._alarm_confirmed:
            # Confirmar la hora configurada.
            self._alarm_config = (
                self._alarm_hour if self._alarm_hour is not None else 0,
                self._alarm_minute if self._alarm_minute is not None else 0,
            )
            self._alarm_confirmed = True
            # El color del botón 4 ALRM (rojo/verde) cambia: repintar.
            self._force_full = True
        else:
            # Desactivar (quedando seleccionado el modo ALRM).
            # La configuración se descarta y el contador vuelve a 00:00.
            self._reset_alarm()
            # El verde desaparece: repintar.
            self._force_full = True

    def _check_alarm(self, now: _dt.datetime) -> None:
        if self._alarm_config is None or self._alarm_triggered or self._alarm_sounding:
            return
        if (now.hour, now.minute) == self._alarm_config and now.second == 0:
            # La alarma se dispara una sola vez, al llegar el minuto
            # programado cuando los segundos llegan a 00.
            self._alarm_triggered = True
            self._alarm_sounding = True
            self._native_notify(
                "EVANCLOCK",
                f"Alarma: {self._alarm_config[0]:02d}:{self._alarm_config[1]:02d}",
            )

    def _stop_alarm(self) -> None:
        # Detener el sonido: la alarma queda desactivada y la
        # configuración se descarta (contador en 00:00).
        self._reset_alarm()
        self._alarm_flash_on = False
        # El verde del botón 4 ALRM desaparece: repintar la escena.
        self._force_full = True

    def _native_notify(self, title: str, message: str) -> None:
        """Notificación directa por D-Bus (Jeepney), sin notify-send."""
        try:
            from jeepney import DBusAddress, new_method_call
            from jeepney.io.blocking import open_dbus_connection
            conn = open_dbus_connection(bus="SESSION")
            try:
                msg = new_method_call(
                    DBusAddress(
                        "/org/freedesktop/Notifications",
                        bus_name="org.freedesktop.Notifications",
                        interface="org.freedesktop.Notifications",
                    ),
                    "Notify",
                    "susssasa{sv}i",
                    ("evanclock", 0, "", title, message, [], {}, -1),
                )
                conn.send_and_get_reply(msg, timeout=1)
            finally:
                conn.close()
        except Exception:
            pass

    def _sound_active(self) -> bool:
        """True si hay un sonido en curso (alarma o aviso de TEMP en cero)."""
        if self._alarm_sounding:
            return True
        return self.mode == MODE_TEMP and self._temp_zero_active and not self._temp_running

    def _leave_mode(self) -> None:
        if self.mode == MODE_CHRO:
            self._reset_chro()
        if self.mode == MODE_TEMP:
            self._reset_temp()

    def activate_button(self, name: str) -> None:
        """Pulsación de un botón de modo (teclas 1-4)."""
        if name == MODE_HOUR:
            if self.mode == MODE_HOUR:
                self.toggle_hour_format()
            else:
                self._leave_mode()
                self.mode = MODE_HOUR
            self._force_full = True
        elif name == MODE_CHRO:
            if self.mode == MODE_CHRO:
                return  # pulsar 2 dentro de CHRO no hace nada
            self._leave_mode()
            self.mode = MODE_CHRO
            self._reset_chro()
            self._force_full = True
        elif name == MODE_TEMP:
            if self.mode == MODE_TEMP:
                return  # pulsar 3 dentro de TEMP no hace nada
            self._leave_mode()
            self.mode = MODE_TEMP
            self._reset_temp()
            self._force_full = True
        elif name == MODE_ALRM:
            if self.mode == MODE_ALRM:
                return  # pulsar 4 dentro de ALRM no hace nada
            self._leave_mode()
            self.mode = MODE_ALRM
            # No se reinicia la alarma: conservar la configuración
            # mientras la alarma esté configurada y activa.
            self._force_full = True
        # El botón 4 ya no existe: los modos son HOUR, CHRO, TEMP y ALRM.

    # -- señales -----------------------------------------------------------
    def _on_winch(self, signum, frame):
        self._resize = True

    def _on_term(self, signum, frame):
        self.running = False
        self._resize = True

    def install_signals(self) -> None:
        try:
            signal.signal(signal.SIGWINCH, self._on_winch)
            signal.signal(signal.SIGTERM, self._on_term)
            signal.signal(signal.SIGHUP, self._on_term)
        except Exception:
            pass

    # -- entrada -----------------------------------------------------------
    def handle_input(self, data: bytes) -> None:
        if not data:
            return
        if self._sound_active():
            # Mientras suena (alarma o aviso de TEMP en cero), la única
            # acción disponible es pulsar la barra espaciadora.
            if data == b' ':
                if self._alarm_sounding:
                    self._stop_alarm()
                else:
                    self.toggle_temp()
            return
        if getattr(self, '_help_open', False):
            # Ayuda abierta: solo H/h o Esc la cierran; q/Ctrl-C salen.
            for b in data:
                if b in (ord("q"), ord("Q"), 3):
                    self.running = False
                    return
            if data == b"\x1b" or data in (b"h", b"H"):
                self._help_open = False
                self._force_full = True
            return
        i = 0
        n = len(data)
        while i < n:
            b = data[i]
            if b in (ord("q"), ord("Q"), 3):  # q, Q, Ctrl-C
                self.running = False
                return
            if b == 27 and i + 2 < n and data[i + 1] == 0x5B and data[i + 2] in (0x41, 0x42, 0x43, 0x44):
                # Flechas del teclado: en modo TEMP detenido ajustan min/seg.
                seq = bytes(data[i:i + 3])
                i += 3
                if self.mode == MODE_TEMP and not self._temp_running:
                    if seq == b"\x1b[A":
                        self._temp_adjust(60)   # arriba: +1 minuto
                    elif seq == b"\x1b[B":
                        self._temp_adjust(-60)  # abajo: -1 minuto
                    elif seq == b"\x1b[C":
                        self._temp_adjust(1)    # derecha: +1 segundo
                    else:
                        self._temp_adjust(-1)   # izquierda: -1 segundo
                elif self.mode == MODE_ALRM:
                    # Alarma: ↑/↓ horas (0-23), →/← minutos (0-59).
                    # Cualquier ajuste desactiva la alarma confirmada.
                    if seq == b"\x1b[A":
                        self._alarm_hour = min(23, (self._alarm_hour or 0) + 1)
                    elif seq == b"\x1b[B":
                        self._alarm_hour = max(0, (self._alarm_hour or 0) - 1)
                    elif seq == b"\x1b[C":
                        self._alarm_minute = min(59, (self._alarm_minute or 0) + 1)
                    else:
                        self._alarm_minute = max(0, (self._alarm_minute or 0) - 1)
                    if self._alarm_confirmed:
                        # Modificar la hora desactiva la alarma: el botón
                        # 4 ALRM vuelve a rojo.
                        self._alarm_confirmed = False
                        self._force_full = True
                continue
            if b == 27:  # ESC: solo si es una pulsación aislada
                if n == 1:
                    self.running = False
                    return
                # Secuencia de escape (flechas, etc.): ignorar el bloque.
                i += 1
                while i < n and 32 <= data[i] <= 126:
                    i += 1
                continue
            if b in (ord("h"), ord("H")):
                self._help_open = True
                self._force_full = True
                return
            if b in (ord("r"), ord("R")):
                self._force_full = True
            elif b == 32:  # espacio: actúa en CHRO, TEMP y ALRM
                if self.mode in (MODE_CHRO, MODE_TEMP, MODE_ALRM):
                    try:
                        if self.mode == MODE_CHRO:
                            self.toggle_stopwatch()
                        elif self.mode == MODE_TEMP:
                            self.toggle_temp()
                        else:
                            self.toggle_alarm()
                    except Exception:
                        pass
            elif ord("1") <= b <= ord("4"):
                idx = b - ord("1")
                if idx < len(BUTTONS):
                    try:
                        self.activate_button(BUTTONS[idx]["name"])
                    except Exception:
                        pass
            i += 1

    # -- capa dinámica -----------------------------------------------------
    def _display_state(self, now: _dt.datetime | None = None) -> tuple[str, str, str]:
        """(4 dígitos grandes, 2 dígitos pequeños, sufijo AM/PM o '')."""
        if self.mode == MODE_TEMP:
            self._temp_sync()
            return self._temp_display()
        if self.mode == MODE_ALRM:
            return self._alarm_display()
        if self.mode == MODE_CHRO:
            total = self.chro_centis()
            mm = total // 6000
            ss = (total // 100) % 60
            cc = total % 100
            return f"{mm:02d}{ss:02d}", f"{cc:02d}", ""
        if now is None:
            now = _dt.datetime.now()
        shown_hh, suffix = display_hour(now.hour, self.hour12)
        return f"{shown_hh:02d}{now.minute:02d}", f"{now.second:02d}", suffix

    def _small_png(
        self, W: int, H: int, digits: str, suffix: str = "", alarm_visual: bool = False
    ) -> tuple[bytes, int, int]:
        key = (digits, suffix, alarm_visual)
        info = self._small_png_cache.get(key)
        if info is None:
            info = _small_layer_png(W, H, digits, suffix, alarm_visual=alarm_visual)
            self._small_png_cache[key] = info
        return info

    def _is_wezterm(self) -> bool:
        return bool(
            os.environ.get("WEZTERM_PANE")
            or os.environ.get("TERM_PROGRAM") == "WezTerm"
        )

    def _invalidate_render_cache(self) -> None:
        self._base_png_cache.clear()
        self._base_cache_dims = None
        self._digit_img_cache.clear()
        self._digit_img_cache_dims = None
        self._slot_prev.clear()
        self._transmitted_ids = set()
        self._base_id_map = {}

    def _ensure_render_cache(self, W: int, H: int) -> None:
        if self._base_cache_dims != (W, H):
            self._base_png_cache.clear()
            self._base_cache_dims = (W, H)
        if self._digit_img_cache_dims != (W, H):
            self._digit_img_cache.clear()
            self._digit_img_cache_dims = (W, H)
            self._slot_prev.clear()
            self._transmitted_ids = set()

    def _base_png_cached(self, W: int, H: int, mode: str, alrm_active: bool, alarm_visual: bool) -> bytes:
        key = (W, H, mode, alrm_active, alarm_visual)
        png = self._base_png_cache.get(key)
        if png is None:
            base = _base_layer(W, H, mode, alrm_active, alarm_visual=alarm_visual)
            png = _png_bytes(base)
            self._base_png_cache[key] = png
        return png

    def _slot_image(self, key: tuple, box: tuple[int,int,int,int], paint_fn) -> tuple[bytes,str,str]:
        """Devuelve (png_final, at, offset) listo para kitty/wezterm, cacheado."""
        W, H = self.dims
        cache_key = (key, 'wz' if self._is_wezterm() else 'kitty')
        cached = self._digit_img_cache.get(cache_key)
        if cached is not None:
            return cached
        png, px, py = _region_png(W, H, box, paint_fn)
        if self._is_wezterm():
            png, at, off = self._wezterm_layer(png, px, py)
        else:
            at, off = self._placement(px, py)
        cached = (png, at, off)
        self._digit_img_cache[cache_key] = cached
        return cached

    def _transmit_or_place(self, image_id: int, png: bytes, at: str, offset: str, z: int) -> str:
        if image_id in getattr(self, '_transmitted_ids', set()):
            # ya transmitida: solo colocar
            return at + f"\x1b_Ga=p,i={image_id},p=1,z={z}{offset},q=2,C=1\x1b\\"
        self._transmitted_ids.add(image_id)
        return at + kitty_transmit_display(image_id, 1, png, f",z={z}{offset}")

    def _big_slot_box(self, k: int) -> tuple[int,int,int,int]:
        x = A.BIG_ORIGINS[k]
        return (x - 2, A.BIG_TOP - 2, x + 96, A.BIG_TOP + 196)

    def _small_slot_box(self, k: int) -> tuple[int,int,int,int]:
        x = A.SMALL_ORIGINS[k]
        return (x - 2, A.SMALL_TOP - 2, x + 74, A.SMALL_TOP + 144)

    def _slot_id(self, kind: str, slot: int, value: str, alarm_visual: bool) -> int:
        av = 1 if alarm_visual else 0
        if kind == 'big':
            return 100 + slot * 40 + int(value) * 2 + av
        if kind == 'small':
            return 300 + slot * 40 + int(value) * 2 + av
        if kind == 'colon_big':
            return 500 + av
        if kind == 'colon_small':
            return 510 + av
        if kind == 'ampm':
            v = 1 if value == 'PM' else 0
            return 520 + v * 2 + av
        raise ValueError(kind)

    def _render_big_digit_only(self, img, ex, ey, ox, oy, slot: int, ch: str, alarm_visual: bool) -> None:
        p = Painter(img, ex, ey, ox, oy, alarm_visual=alarm_visual)
        cx = A.BIG_ORIGINS[slot]
        cy = A.BIG_TOP
        for seg in DIGIT_SEGMENTS[ch]:
            d = A.BIG_SEGMENTS[seg]
            p.hex_segment(d["rows"], cx + d["x"], cy + d["y"], INK)

    def _render_small_digit_only(self, img, ex, ey, ox, oy, slot: int, ch: str, alarm_visual: bool) -> None:
        p = Painter(img, ex, ey, ox, oy, alarm_visual=alarm_visual)
        cx = A.SMALL_ORIGINS[slot]
        cy = A.SMALL_TOP
        for seg in DIGIT_SEGMENTS[ch]:
            d = A.SMALL_SEGMENTS[seg]
            p.hex_segment(d["rows"], cx + d["x"], cy + d["y"], INK)

    def _render_big_colon_only(self, img, ex, ey, ox, oy, alarm_visual: bool) -> None:
        p = Painter(img, ex, ey, ox, oy, alarm_visual=alarm_visual)
        for name in ("big_top", "big_bottom"):
            d = A.COLON_DOTS[name]
            p.rect(d["x"], d["y"], d["x"] + 7, d["y"] + 9, INK)

    def _render_small_colon_only(self, img, ex, ey, ox, oy, alarm_visual: bool) -> None:
        p = Painter(img, ex, ey, ox, oy, alarm_visual=alarm_visual)
        for name in ("small_top", "small_bottom"):
            d = A.COLON_DOTS[name]
            p.rect(d["x"], d["y"], d["x"] + 9, d["y"] + 9, INK)

    def _render_ampm_only(self, img, ex, ey, ox, oy, suffix: str, alarm_visual: bool) -> None:
        p = Painter(img, ex, ey, ox, oy, alarm_visual=alarm_visual)
        d = A.SPRITES["ampm_am" if suffix == "AM" else "ampm_pm"]
        p.bitmap(d["rows"], d["x"], d["y"], UI_TEXT)

    def _update_slots(self, now: _dt.datetime, alarm_visual: bool, force: bool=False):
        W, H = self.dims
        self._ensure_render_cache(W, H)
        big_digits, small_digits, suffix = self._display_state(now)
        seq = ""
        z = self._next_z()
        def set_slot(slot_name, sid, box, key, paint_fn):
            nonlocal seq
            prev = self._slot_prev.get(slot_name)
            if not force and prev == sid:
                return
            png, at, off = self._slot_image(key, box, paint_fn)
            seq += self._transmit_or_place(sid, png, at, off, z)
            if prev is not None and prev != sid:
                seq += kitty_delete_placement(prev)
            self._slot_prev[slot_name] = sid

        for i, ch in enumerate(big_digits):
            sid = self._slot_id('big', i, ch, alarm_visual)
            box = self._big_slot_box(i)
            key = ('big', W, H, i, ch, alarm_visual)
            set_slot(f"big{i}", sid, box, key, lambda im,ex,ey,ox,oy,i=i,ch=ch,av=alarm_visual: self._render_big_digit_only(im,ex,ey,ox,oy,i,ch,av))

        colon_big_id = self._slot_id('colon_big', 0, '', alarm_visual)
        box = (A.COLON_DOTS['big_top']['x']-2, A.COLON_DOTS['big_top']['y']-2, A.COLON_DOTS['big_bottom']['x']+12, A.COLON_DOTS['big_bottom']['y']+12)
        key=('colon_big',W,H,alarm_visual)
        set_slot('colon_big', colon_big_id, box, key, lambda im,ex,ey,ox,oy,av=alarm_visual: self._render_big_colon_only(im,ex,ey,ox,oy,av))

        for i, ch in enumerate(small_digits):
            sid = self._slot_id('small', i, ch, alarm_visual)
            box = self._small_slot_box(i)
            key=('small',W,H,i,ch,alarm_visual)
            set_slot(f"small{i}", sid, box, key, lambda im,ex,ey,ox,oy,i=i,ch=ch,av=alarm_visual: self._render_small_digit_only(im,ex,ey,ox,oy,i,ch,av))

        colon_small_id = self._slot_id('colon_small', 0, '', alarm_visual)
        box=(A.COLON_DOTS['small_top']['x']-2, A.COLON_DOTS['small_top']['y']-2, A.COLON_DOTS['small_bottom']['x']+12, A.COLON_DOTS['small_bottom']['y']+12)
        key=('colon_small',W,H,alarm_visual)
        set_slot('colon_small', colon_small_id, box, key, lambda im,ex,ey,ox,oy,av=alarm_visual:self._render_small_colon_only(im,ex,ey,ox,oy,av))

        ampm_name = suffix or ''
        desired = ('ampm', ampm_name, alarm_visual)
        prev = self._slot_prev.get('ampm')
        if force or prev != desired:
            if prev and prev[1]:
                old_id = self._slot_id('ampm',0,prev[1],prev[2])
                seq += kitty_delete_placement(old_id)
            if ampm_name:
                aid = self._slot_id('ampm',0,ampm_name,alarm_visual)
                d = A.SPRITES["ampm_am" if ampm_name == "AM" else "ampm_pm"]
                box=(d['x']-2, d['y']-2, d['x']+len(d['rows'][0])+2, d['y']+len(d['rows'])+2)
                key=('ampm',W,H,ampm_name,alarm_visual)
                png,at,off=self._slot_image(key,box,lambda im,ex,ey,ox,oy,s=ampm_name,av=alarm_visual:self._render_ampm_only(im,ex,ey,ox,oy,s,av))
                seq += self._transmit_or_place(aid,png,at,off,z)
            self._slot_prev['ampm']=desired

        self.last_big = big_digits
        self.last_small = small_digits + suffix
        return seq

    def _next_z(self) -> int:
        self.ov_z += 1
        if self.ov_z > 2_000_000_000:  # desbordamiento teórico tras décadas encendido
            self.ov_z = 1
        return self.ov_z

    def _placement(self, px: int, py: int) -> tuple[str, str]:
        """Cursor celda + claves X/Y para colocar una capa recortada en (px, py)."""
        geo = self.geo
        cw = geo.cell_w if geo is not None and geo.cell_w > 0 else 1.0
        ch = geo.cell_h if geo is not None and geo.cell_h > 0 else 1.0
        col = int(px // cw) + 1
        row = int(py // ch) + 1
        X = int(round(px - (col - 1) * cw))
        Y = int(round(py - (row - 1) * ch))
        if cw >= 1 and X >= cw:
            col += int(X // cw)
            X = int(round(X % cw))
        if ch >= 1 and Y >= ch:
            row += int(Y // ch)
            Y = int(round(Y % ch))
        X = max(0, min(X, max(0, int(cw) - 1)))
        Y = max(0, min(Y, max(0, int(ch) - 1)))
        return cup(row, col), f",X={X},Y={Y}"

    def _wezterm_layer(self, png: bytes, px: int, py: int) -> tuple[bytes, str, str]:
        """WezTerm: alinea a celda anterior y rellena con transparencia (sin X/Y)."""
        geo = self.geo
        cw = geo.cell_w if geo is not None and geo.cell_w > 0 else 1.0
        ch = geo.cell_h if geo is not None and geo.cell_h > 0 else 1.0
        col = int(px // cw) + 1
        row = int(py // ch) + 1
        X = int(round(px - (col - 1) * cw))
        Y = int(round(py - (row - 1) * ch))
        if cw >= 1 and X >= cw:
            col += int(X // cw)
            X = int(round(X % cw))
        if ch >= 1 and Y >= ch:
            row += int(Y // ch)
            Y = int(round(Y % ch))
        X = max(0, min(X, max(0, int(cw) - 1)))
        Y = max(0, min(Y, max(0, int(ch) - 1)))
        if X == 0 and Y == 0:
            return png, cup(row, col), ""
        img = Image.open(io.BytesIO(png)).convert("RGBA")
        padded = Image.new("RGBA", (img.size[0] + X, img.size[1] + Y), (0, 0, 0, 0))
        padded.paste(img, (X, Y))
        return _png_bytes(padded), cup(row, col), ""

    def _swap_layer(
        self, ids: tuple[int, int], current: int | None,
        png: bytes, px: int, py: int,
    ) -> tuple[int, str]:
        """Coloca una capa dinámica (id alterno), retira la anterior y devuelve (id, secuencia)."""
        new_id = ids[1] if current == ids[0] else ids[0]
        z = self._next_z()
        if self._is_wezterm():
            png, at, offset = self._wezterm_layer(png, px, py)
        else:
            at, offset = self._placement(px, py)
        seq = at + kitty_transmit_display(new_id, 1, png, f",z={z}{offset}")
        if current is not None:
            seq += kitty_delete_image(current)
        return new_id, seq

    def send_clock_update(self, now: _dt.datetime, full: bool, force_full_render: bool = False) -> None:
        if self.protocol != "kitty":
            return
        if full or self.geo is None or self.dims[0] <= 0 or self.dims[1] <= 0:
            self.draw_full(now, force_full_render)
            return
        self.draw_overlay(now)

    def _debug_log(self, text: str) -> None:
        path = os.environ.get("EVANCLOCK_DEBUG")
        if not path:
            return
        try:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(text + "\n")
        except OSError:
            pass

    def draw_full(self, now: _dt.datetime, force_full_render: bool = False) -> None:
        t0 = time.monotonic()
        geo = get_geometry(self.tty)
        self.geo = geo
        W, H = geo.xpix, geo.ypix
        if W < 48 or H < 24:
            # Ventana diminuta: limpiar y esperar a que crezca.
            self.tty.write(kitty_delete_all_placements() + "\x1b[2J\x1b[H")
            self.dims = (0, 0)
            self.big_id = self.small_id = None
            self.last_big = self.last_small = None
            self.last_hms = (now.hour, now.minute, now.second)
            self._wz_base_sent = False
            self._wz_alarm_base_sent = False
            self._wz_active_base = None
            self._wz_need_base = True
            self._invalidate_render_cache()
            self._debug_log(f"tiny {W}x{H} mode={self.mode} t={time.monotonic() - t0:.3f}")
            return

        dims_changed = (self.dims != (W, H))
        if dims_changed:
            self._small_png_cache.clear()
            self._small_cache_dims = (W, H)
            self._invalidate_render_cache()
            self._wz_base_sent = False
            self._wz_alarm_base_sent = False
            self._wz_active_base = None
            self._wz_need_base = True
            self._slot_prev.clear()
        self.dims = (W, H)
        self._ensure_render_cache(W, H)

        alarm_visual = bool(self._sound_active() and getattr(self, "_alarm_flash_on", False))
        mode_key = (W, H, self.mode, self._alarm_confirmed)
        need_base = dims_changed or self._wz_need_base or (not self._wz_base_sent)
        seq = ""

        # base
        base_state = (self.mode, self._alarm_confirmed, False)
        alarm_base_state = (self.mode, self._alarm_confirmed, True)
        def base_id_for(state):
            if not hasattr(self,'_base_id_map'): self._base_id_map={}
            if state not in self._base_id_map:
                self._base_id_map[state]=900+len(self._base_id_map)
            return self._base_id_map[state]
        if need_base:
            self._base_id_map = {}
            base_png = self._base_png_cached(W, H, self.mode, self._alarm_confirmed, False)
            bid = base_id_for(base_state)
            seq += "\x1b[2J" + cup(1, 1) + kitty_transmit_display(bid, 1, base_png, ",z=0")
            self._transmitted_ids.add(bid)
            # reset previous placements state (screen cleared)
            self._slot_prev.clear()
            # keep transmitted ids for base ids unknown; cleared screen means placements gone but data may remain; safest reset
            self._transmitted_ids = {bid}
            self._wz_base_png = base_png
            self._wz_base_key = mode_key
            self._wz_base_sent = True
            self._wz_alarm_base_png = None
            self._wz_alarm_base_sent = False
            self._wz_active_base = ('normal', bid)
            self._wz_need_base = False
        else:
            if self._wz_base_key != mode_key:
                base_png = self._base_png_cached(W, H, self.mode, self._alarm_confirmed, False)
                self._wz_base_png = base_png
                self._wz_base_key = mode_key
                self._wz_alarm_base_png = None
                self._wz_alarm_base_sent = False
                bid = base_id_for(base_state)
                seq += cup(1, 1) + self._transmit_or_place_base(bid, base_png, 0)
                # hide previous base placement if different
                prev = self._wz_active_base
                if isinstance(prev, tuple) and prev[1] != bid:
                    seq += kitty_delete_placement(prev[1])
                self._wz_active_base = ('normal', bid)
            if (not self._sound_active()) and isinstance(self._wz_active_base, tuple) and self._wz_active_base[0] == 'alarm':
                base_png = self._wz_base_png or self._base_png_cached(W, H, self.mode, self._alarm_confirmed, False)
                bid = base_id_for(base_state)
                seq += cup(1, 1) + self._transmit_or_place_base(bid, base_png, 0)
                prev = self._wz_active_base
                if prev[1] != bid:
                    seq += kitty_delete_placement(prev[1])
                self._wz_active_base = ('normal', bid)

        # parpadeo alarma/temp: alternar bases ya generadas/enviadas
        if self._sound_active():
            if self._wz_alarm_base_png is None:
                self._wz_alarm_base_png = self._base_png_cached(W, H, self.mode, self._alarm_confirmed, True)
            alarm_bid = base_id_for(alarm_base_state)
            norm_bid = base_id_for(base_state)
            if alarm_visual and not (isinstance(self._wz_active_base, tuple) and self._wz_active_base == ('alarm', alarm_bid)):
                seq += cup(1, 1) + self._transmit_or_place_base(alarm_bid, self._wz_alarm_base_png, 0)
                if isinstance(self._wz_active_base, tuple) and self._wz_active_base[1] != alarm_bid:
                    seq += kitty_delete_placement(self._wz_active_base[1])
                self._wz_active_base = ('alarm', alarm_bid)
            elif (not alarm_visual) and not (isinstance(self._wz_active_base, tuple) and self._wz_active_base == ('normal', norm_bid)):
                base_png = self._wz_base_png or self._base_png_cached(W, H, self.mode, self._alarm_confirmed, False)
                seq += cup(1, 1) + self._transmit_or_place_base(norm_bid, base_png, 0)
                if isinstance(self._wz_active_base, tuple) and self._wz_active_base[1] != norm_bid:
                    seq += kitty_delete_placement(self._wz_active_base[1])
                self._wz_active_base = ('normal', norm_bid)
        else:
            self._wz_alarm_base_png = None
            self._wz_alarm_base_sent = False

        # dígitos (solo posiciones que cambian; imágenes transmitidas una vez)
        seq += self._update_slots(now, alarm_visual, force=need_base)

        self.tty.write(seq)
        self.last_hms = (now.hour, now.minute, now.second)
        self._debug_log(f"draw {W}x{H} mode={self.mode} alarm_vis={alarm_visual} need_base={need_base} t={time.monotonic() - t0:.3f}")

    def _transmit_or_place_base(self, image_id: int, png: bytes, z: int) -> str:
        if image_id in getattr(self, '_transmitted_ids', set()):
            return f"\x1b_Ga=p,i={image_id},p=1,z={z},q=2,C=1\x1b\\"
        self._transmitted_ids.add(image_id)
        return kitty_transmit_display(image_id, 1, png, f",z={z}")

    def _wz_cell_box(self, box: tuple[int, int, int, int]) -> tuple[int, int, int, int, int, int]:
        geo = self.geo
        W, H = self.dims
        cw = geo.cell_w if geo is not None and geo.cell_w > 0 else 1.0
        ch = geo.cell_h if geo is not None and geo.cell_h > 0 else 1.0
        Wf, Hf, ox, oy = _fit_size(W, H)
        ex, ey = Wf / FULL_W, Hf / FULL_H
        fx0 = ox + int(round(box[0] * ex))
        fy0 = oy + int(round(box[1] * ey))
        fx1 = ox + int(round(box[2] * ex))
        fy1 = oy + int(round(box[3] * ey))
        col0 = int(fx0 // cw)
        row0 = int(fy0 // ch)
        col1 = int(math.ceil(fx1 / cw))
        row1 = int(math.ceil(fy1 / ch))
        px0 = max(0, int(round(col0 * cw)))
        py0 = max(0, int(round(row0 * ch)))
        px1 = min(W, int(round(col1 * cw)))
        py1 = min(H, int(round(row1 * ch)))
        if px1 <= px0: px1 = min(W, px0 + max(1, int(round(cw))))
        if py1 <= py0: py1 = min(H, py0 + max(1, int(round(ch))))
        return px0, py0, px1, py1, px0, py0

    def _wz_patch_png(self, img: Image.Image, box: tuple[int, int, int, int]) -> tuple[bytes, int, int]:
        px0, py0, px1, py1, _, _ = self._wz_cell_box(box)
        crop = img.crop((px0, py0, px1, py1))
        return _png_bytes(crop), px0, py0

    def _wz_place(self, image_id: int, png: bytes, px: int, py: int, z: int) -> str:
        geo = self.geo
        cw = geo.cell_w if geo is not None and geo.cell_w > 0 else 1.0
        ch = geo.cell_h if geo is not None and geo.cell_h > 0 else 1.0
        col = int(px // cw) + 1
        row = int(py // ch) + 1
        return cup(row, col) + kitty_transmit_display(image_id, 1, png, f",z={z}")

    def _wz_mode_patch_box(self) -> tuple[int, int, int, int]:
        return (198, 390, 960, 480)

    def _wz_render_base(self, W: int, H: int, active_mode: str, alrm_active: bool, alarm_visual: bool) -> bytes:
        return self._base_png_cached(W, H, active_mode, alrm_active, alarm_visual)

    def _draw_full_wezterm(self, now: _dt.datetime, t0: float) -> None:
        # Ruta unificada: draw_full ya maneja kitty/wezterm.
        self.draw_full(now)

    def draw_overlay(self, now: _dt.datetime) -> bool:
        if self.geo is None or self.dims[0] <= 0 or self.dims[1] <= 0:
            self.draw_full(now)
            return True
        alarm_visual = bool(self._sound_active() and getattr(self, "_alarm_flash_on", False))
        # overlay no cambia fondo; solo dígitos
        big_digits, small_digits, suffix = self._display_state(now)
        small_key = small_digits + suffix
        if big_digits == self.last_big and small_key == self.last_small and not alarm_visual and self._wz_active_base != 'alarm':
            return False
        seq = self._update_slots(now, alarm_visual, force=False)
        if seq:
            self.tty.write(seq)
        self.last_hms = (now.hour, now.minute, now.second)
        return bool(seq)

    # -- bucle principal gráfico ------------------------------------------
    def _seconds_to_next_update(self) -> float | None:
        if self.mode == MODE_CHRO:
            if not self._chro_running:
                return None
            rem_ns = 10_000_000 - (self.chro_elapsed_ns() % 10_000_000)
            return max(0.0, rem_ns / 1e9 + 0.0006)
        if self.mode == MODE_TEMP:
            if not self._temp_running or self._temp_target_cs is None:
                return None
            start = self._temp_start_ns or 0
            elapsed = max(0, time.monotonic_ns() - start)
            rem_ns = 10_000_000 - (elapsed % 10_000_000)
            return max(0.0, rem_ns / 1e9 + 0.0006)
        return max(0.0, 1.0 - (time.time() % 1.0) + 0.004)

    def run_kitty(self) -> None:
        self.install_signals()
        self.tty.write(kitty_delete_all_placements())
        self._invalidate_render_cache()
        self._wz_need_base = True
        self.draw_full(_dt.datetime.now())
        while self.running:
            if self._resize:
                # debounce: regenerar solo una vez terminado el cambio
                deadline = time.monotonic() + 0.15
                while time.monotonic() < deadline:
                    time.sleep(0.03)
                    if self._resize:
                        self._resize = False
                        deadline = time.monotonic() + 0.15
                self._resize = False
                if self._help_open:
                    self._help_drawn = False
                    self._draw_help()
                else:
                    self.draw_full(_dt.datetime.now())
                continue
            if self._force_full:
                self._force_full = False
                if self._help_open:
                    self._help_drawn = False
                    self._draw_help()
                else:
                    self.draw_full(_dt.datetime.now())
                continue
            if self._help_open:
                now = _dt.datetime.now()
                # Mantener temporizador/alarma funcionando detrás.
                self._display_state(now)
                self._check_alarm(now)
                if self._sound_active():
                    # Si salta un aviso, cerrar ayuda y mostrarlo.
                    self._help_open = False
                    self._help_drawn = False
                    self._force_full = True
                    continue
                if not self._help_drawn:
                    self._draw_help()
                wait_s = self._seconds_to_next_update()
                deadline = time.monotonic() + (wait_s if wait_s is not None else 0.25)
                while self.running and not self._resize and not self._force_full and self._help_open:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    chunk = self.tty.read(min(remaining, 0.25))
                    if chunk:
                        self.handle_input(chunk)
                        break
                continue
            if self._sound_active():
                # Sonido en curso (alarma o aviso de TEMP en cero):
                # solo la barra espaciadora tiene efecto.
                self._alarm_flash_on = not self._alarm_flash_on
                self.tty.write("\x07")
                if not self._alarm_sounding:
                    self._temp_blink_on = not self._temp_blink_on
                self.draw_full(_dt.datetime.now())
                deadline = time.monotonic() + 0.5
                while self.running and not self._resize and not self._force_full:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    chunk = self.tty.read(min(remaining, 0.1))
                    if chunk:
                        self.handle_input(chunk)
                        break
                if not self._sound_active():
                    self._alarm_flash_on = False
                    self._force_full = True
                continue
            now = _dt.datetime.now()
            self._check_alarm(now)
            self.draw_overlay(now)
            wait_s = self._seconds_to_next_update()
            deadline = time.monotonic() + (wait_s if wait_s is not None else 0.25)
            while self.running and not self._resize and not self._force_full:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                chunk = self.tty.read(min(remaining, 0.25))
                if chunk:
                    self.handle_input(chunk)
                    break

    _FONT = {
        "0": ("██████", "██  ██", "██  ██", "██  ██", "██████"),
        "1": ("  ███ ", " ████ ", "   ██ ", "   ██ ", " █████"),
        "2": ("██████", "    ██", "██████", "██    ", "██████"),
        "3": ("██████", "    ██", " █████", "    ██", "██████"),
        "4": ("██  ██", "██  ██", "██████", "    ██", "    ██"),
        "5": ("██████", "██    ", "██████", "    ██", "██████"),
        "6": ("██████", "██    ", "██████", "██  ██", "██████"),
        "7": ("██████", "    ██", "   ██ ", "  ██  ", "  ██  "),
        "8": ("██████", "██  ██", "██████", "██  ██", "██████"),
        "9": ("██████", "██  ██", "██████", "    ██", "██████"),
        ":": ("      ", "  ██  ", "      ", "  ██  ", "      "),
    }

    @classmethod
    def _big_text(cls, text: str) -> list[str]:
        rows = [""] * 5
        for ch in text:
            glyph = cls._FONT.get(ch) or ("      ",) * 5
            for r in range(5):
                rows[r] += glyph[r] + " "
        return rows

    def _help_lines(self) -> list[str]:
        return [
            "AYUDA",
            "",
            "GENERAL",
            "  H / Esc      Cerrar ayuda",
            "  q / Ctrl-C   Salir",
            "  1-4          Modo HOUR / CHRO / TEMP / ALRM",
            "",
            "HOUR (1)",
            "  1            Alternar 24 h / 12 h",
            "",
            "CHRO (2)",
            "  Espacio      Iniciar / pausar",
            "",
            "TEMP (3, cuenta detenida)",
            "  Arriba/Abajo ±1 minuto",
            "  Izq/Der      ±1 segundo",
            "  Espacio      Iniciar / pausar (en 00:00, parar aviso)",
            "",
            "ALRM (4)",
            "  Arriba/Abajo ±1 hora",
            "  Izq/Der      ±1 minuto",
            "  Espacio      Confirmar / desactivar (al sonar, solo Espacio)",
        ]

    def _render_help_ansi(self, cols: int, rows: int) -> str:
        lines = self._help_lines()
        max_w = max((len(s) for s in lines), default=0)
        # Si la ventana es muy pequeña, recortar sin romper.
        avail_w = max(1, cols)
        avail_h = max(1, rows)
        top = max(0, (avail_h - len(lines)) // 2)
        left = max(0, (avail_w - min(max_w, avail_w)) // 2)
        seq = ["\x1b[2J\x1b[H"]
        for i, text in enumerate(lines[:avail_h]):
            row = top + i + 1
            if row > avail_h:
                break
            shown = text[:avail_w]
            pad = max(0, min(left, max(0, avail_w - len(shown))))
            seq.append(f"\x1b[{row};1H\x1b[0m\x1b[38;2;239;148;10m{' ' * pad}{shown}\x1b[K")
        seq.append("\x1b[0m")
        return "".join(seq)

    def _draw_help(self) -> None:
        cols, rows, _, _ = _winsize(self.tty.in_fd)
        if cols <= 0 or rows <= 0:
            cols, rows = 80, 24
        if self.protocol == "kitty":
            # Quitar imagen del reloj y mostrar solo texto sobre negro.
            seq = kitty_delete_all_placements() + self._render_help_ansi(cols, rows)
            if True:
                self._wz_base_sent = False
                self._wz_alarm_base_sent = False
                self._wz_active_base = None
                self._wz_need_base = True
                self._slot_prev.clear()
                self._transmitted_ids = set()
        else:
            seq = self._render_help_ansi(cols, rows)
        self.tty.write(seq)
        self._help_drawn = True

    def _close_help(self) -> None:
        self._help_open = False
        self._help_drawn = False
        self._force_full = True
        self._wz_need_base = True

    def _text_lines(self, now: _dt.datetime, cols: int, rows: int) -> list[tuple[int, str, str]]:
        if self._text_reason == "unsupported":
            msg = [
                ("1;38;2;123;186;153", "EVANCLOCK · modo texto"),
                ("1;38;2;239;148;10", "Este terminal no confirmó soporte de gráficos (protocolo Kitty)."),
                ("38;2;175;175;175", "Terminales compatibles: Kitty y Ghostty."),
                ("38;2;175;175;175", "También pueden funcionar otras terminales con protocolo gráfico Kitty."),
                ("38;2;175;175;175", "Para forzar gráficos: EVANCLOCK_PROTOCOL=kitty evanclock"),
                ("38;2;175;175;175", "El reloj sigue funcionando en modo texto."),
            ]
        else:
            msg = [
                ("1;38;2;123;186;153", "EVANCLOCK · modo texto (forzado)"),
                ("38;2;175;175;175", "Reloj en modo texto; usa --protocol kitty para gráficos."),
            ]
        big_digits, small_digits, suffix = self._display_state(now)
        clock_rows = self._big_text(f"{big_digits[:2]}:{big_digits[2:]}")
        if self.mode == MODE_CHRO:
            small_line = f"        {small_digits} cs"
            info = (
                f"Modo CHRO · Espacio: {'pausar' if self._chro_running else 'iniciar'} · "
                "1: HOUR · 2: CHRO · 3: TEMP · q: salir"
            )
        elif self.mode == MODE_TEMP:
            unit = "cs" if self._temp_total_cs < 360000 else "s"
            small_line = f"        {small_digits} {unit}"
            info = (
                "Modo TEMP · Espacio: iniciar/pausa · flechas: arriba/abajo ±1 min, "
                "izquierda/derecha ±1 seg · en 00:00 repite el pitido · q: salir"
            )
        elif self.mode == MODE_ALRM:
            small_line = f"        {small_digits}"
            info = (
                "Modo ALRM · flechas: ↑/↓ ±1 h, →/← ±1 min · espacio: confirmar/desactivar · "
                "si suena, solo espacio · q: salir"
            )
        else:
            small_line = f"        {small_digits} s" + (f" {suffix}" if suffix else "")
            info = "Modo HOUR · 1: 24h/12h · 2: CHRO · 3: TEMP · q: salir"
        lines: list[tuple[str, str]] = []
        lines.append(("0", ""))
        lines.extend(msg)
        lines.append(("0", ""))
        for r in clock_rows:
            lines.append(("38;2;239;148;10", r))
        lines.append(("38;2;239;148;10", small_line))
        lines.append(("0", ""))
        lines.append(("38;2;123;186;153", "[1 HOUR] [2 CHRO] [3 TEMP] [4 ALRM]"))
        lines.append(("38;2;140;140;140", info))
        total = len(lines)
        top = max(0, (rows - total) // 2)
        out: list[tuple[int, str, str]] = []
        for i, (color, text) in enumerate(lines):
            pad = max(0, (cols - len(text)) // 2)
            out.append((top + i, color, " " * pad + text))
        return out

    def run_text(self) -> None:
        self.install_signals()
        need_clear = True

        def draw_text():
            nonlocal need_clear
            cols, rows, _, _ = _winsize(self.tty.in_fd)
            if cols <= 0 or rows <= 0:
                cols, rows = 80, 24
            now = _dt.datetime.now()
            self._display_state(now)
            self._check_alarm(now)
            if self._help_open:
                if self._sound_active():
                    # Si salta un aviso, cerrar ayuda y mostrarlo.
                    self._help_open = False
                    self._help_drawn = False
                else:
                    self.tty.write(self._render_help_ansi(cols, rows))
                    self._help_drawn = True
                    return
            if need_clear or not self._help_drawn:
                # need_clear o venimos de ayuda: limpiar pantalla.
                pass
            seq = ["\x1b[2J"] if (need_clear or not self._help_drawn) else ["\x1b[H"]
            need_clear = False
            self._help_drawn = False
            for row, color, text in self._text_lines(now, cols, rows):
                if color == "0":
                    seq.append(f"\x1b[{row + 1};1H\x1b[0m{text}\x1b[K")
                else:
                    seq.append(f"\x1b[{row + 1};1H\x1b[0;{color}m{text}\x1b[K")
            seq.append("\x1b[0m")
            self.tty.write("".join(seq))

        draw_text()
        while self.running:
            if self._resize:
                self._resize = False
                need_clear = True
                self._help_drawn = False
                draw_text()
                continue
            if self._force_full:
                self._force_full = False
                need_clear = True
                self._help_drawn = False
                draw_text()
                continue
            draw_text()
            wait_s = self._seconds_to_next_update()
            deadline = time.monotonic() + (wait_s if wait_s is not None else 0.25)
            while self.running and not self._resize and not self._force_full:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                chunk = self.tty.read(min(remaining, 0.25))
                if chunk:
                    self.handle_input(chunk)
                    break

    # -- arranque ----------------------------------------------------------
    def run(self) -> None:
        if self.protocol == "kitty":
            self.run_kitty()
        else:
            self.run_text()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _parse_time(text: str) -> tuple[int, int, int]:
    parts = text.strip().split(":")
    if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        raise ValueError("formato de hora inválido (usa HH:MM o HH:MM:SS)")
    hh, mm = int(parts[0]), int(parts[1])
    ss = int(parts[2]) if len(parts) == 3 else 0
    if not (0 <= hh < 24 and 0 <= mm < 60 and 0 <= ss < 60):
        raise ValueError("hora fuera de rango (HH 0-23, MM 0-59, SS 0-59)")
    return hh, mm, ss


def _parse_size(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d+)\s*[xX×]\s*(\d+)\s*", text)
    if not m:
        raise ValueError("tamaño inválido (usa ANCHO x ALTO, p. ej. 1600x900)")
    w, h = int(m.group(1)), int(m.group(2))
    if w < 16 or h < 9:
        raise ValueError("tamaño demasiado pequeño (mínimo 16x9)")
    return w, h


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="evanclock",
        description="Reloj de terminal estilo evanclock (protocolo de gráficos de kitty).",
    )
    p.add_argument("--protocol", choices=("auto", "kitty", "text"), default=None,
                   help="protocolo de salida (por defecto auto; o variable EVANCLOCK_PROTOCOL)")
    p.add_argument("--preview", metavar="PNG", default=None,
                   help="genera una vista previa PNG y sale (no requiere terminal)")
    p.add_argument("--size", metavar="ANCHO x ALTO", default=None,
                   help="tamaño del lienzo para --preview (por defecto 1056x570)")
    p.add_argument("--time", metavar="HH:MM[:SS]", default=None,
                   help="hora fija para --preview (por defecto la hora actual)")
    p.add_argument("--format", choices=("24h", "12h"), default=None,
                   help="formato de hora (por defecto: el guardado, o 24h)")
    p.add_argument("--version", action="store_true", help="muestra la versión y sale")
    return p


def render_preview(
    path: str, size: str | None, time_text: str | None, format_text: str | None = None
) -> int:
    try:
        W, H = _parse_size(size) if size else (FULL_W, FULL_H)
        if time_text:
            hh, mm, ss = _parse_time(time_text)
        else:
            now = _dt.datetime.now()
            hh, mm, ss = now.hour, now.minute, now.second
        if format_text == HOUR_FORMAT_12:
            hour12 = True
        elif format_text == HOUR_FORMAT_24:
            hour12 = False
        else:
            hour12 = load_hour_format() == HOUR_FORMAT_12
        img = compose_image(W, H, hh, mm, ss, hour12)
        img.save(path, format="PNG")
    except Exception as exc:  # mensaje claro en CLI
        print(f"evanclock: error al generar la vista previa: {exc}", file=sys.stderr)
        return 2
    fmt = HOUR_FORMAT_12 if hour12 else HOUR_FORMAT_24
    print(
        f"Vista previa guardada en {path} "
        f"({W}x{H}, hora {hh:02d}:{mm:02d}:{ss:02d}, formato {fmt})"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print("evanclock 1.0 (evanclock)")
        return 0
    if args.preview:
        return render_preview(args.preview, args.size, args.time, args.format)

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(
            "evanclock: necesita una terminal interactiva (TTY).\n"
            "Para generar una imagen de prueba usa: evanclock --preview salida.png --time 04:59:37",
            file=sys.stderr,
        )
        return 2

    requested = args.protocol or os.environ.get("EVANCLOCK_PROTOCOL", "auto")
    requested = requested.strip().lower()
    if requested not in ("auto", "kitty", "text"):
        print(f"evanclock: valor de protocolo no reconocido: {requested!r}", file=sys.stderr)
        return 2

    tty = TTY()
    app: ClockApp | None = None
    try:
        tty.enter()
        protocol = detect_protocol(tty, requested)
        fmt_override = None if args.format is None else args.format == HOUR_FORMAT_12
        app = ClockApp(tty, protocol, hour12=fmt_override)
        if protocol == "text":
            app._text_reason = "unsupported" if requested == "auto" else "forced"
        app.run()
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:
        pass
    finally:
        if app is not None:
            app.running = False
        tty.leave(clear_graphics=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
