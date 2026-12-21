"""Draft logos for Dispatch, Helm, Seer and Conn, in the Sigint / Relay / Lattice family.

Every mark is a 64px worn field-equipment tile: rounded case in its own paint, mottle and grime, chipped paint,
rust streaks, three corner screws, one instrument in the middle and a jewel lamp in a chrome bezel at bottom right.

    python make_logos.py OUTDIR
"""
from __future__ import annotations

import math
import pathlib
import sys

# hull top, hull bottom, rim, mottle rgb, chip fill, chip edge, scratch, screw stroke
CASES = {
    "dispatch": ("#8a4a2e", "#2e150c", "#bd8a72", (.31, .17, .11), "#9a7466", "#e0c0b0", "#f2dcd2", "#a8806e"),
    "helm": ("#3e5d58", "#13201e", "#85a59c", (.16, .24, .22), "#6f8682", "#c2d6d0", "#e2eeea", "#7f9a94"),
    "seer": ("#80714f", "#2b2516", "#bbad88", (.26, .23, .15), "#968a6c", "#ddd2b2", "#f0e8d2", "#a39776"),
    "conn": ("#4a4b50", "#151619", "#8e9098", (.20, .20, .22), "#74767e", "#c8cad2", "#e6e7ec", "#8a8c94"),
}
# jewel: highlight, body, shadow, glow
LENS = {
    "dispatch": ("#ffe4dc", "#ff4b3a", "#7a1006", "#ff5a40"),
    "helm": ("#eaffea", "#3be86a", "#0a6a24", "#4cff7c"),
    "seer": ("#ffe6f4", "#ff1d9b", "#780842", "#ff3aa8"),
    "conn": ("#e6f3ff", "#2e96ff", "#0a3a7a", "#3aa0ff"),
}
LABEL = {
    "dispatch": "Dispatch logo: a work board of T-cards in a stenciled ammo-can steel case, one urgent card pulled from its slot",
    "helm": "Helm logo: a brass engine-order telegraph in a walnut case, its handle set and a green lamp lit",
    "seer": "Seer logo: a brass-ringed optical lens in a black crinkle-paint case, a glowing eye behind the iris",
    "conn": "Conn logo: a four-pane console screen in a riveted aluminum case, one pane for each piece of the system",
}
SEEDS = {"dispatch": (11, 29, 13), "helm": (31, 7, 21), "seer": (5, 53, 27), "conn": (19, 37, 3)}


MATERIAL = {
    "dispatch": "ammo-can steel",
    "helm": "Bakelite",
    "seer": "crinkle paint",
    "conn": "riveted aluminum",
}

COMMON_DEFS = '''
    <linearGradient id="frame" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#c4c6cc"/><stop offset=".5" stop-color="#5c5f68"/><stop offset="1" stop-color="#1c1e24"/></linearGradient>
    <filter id="blur" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation=".7"/></filter>
    <filter id="glow" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation=".8" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
    <clipPath id="tile"><rect width="64" height="64" rx="14"/></clipPath>
    <linearGradient id="rust" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#6b3a12" stop-opacity=".8"/><stop offset="1" stop-color="#6b3a12" stop-opacity="0"/></linearGradient>
    <radialGradient id="nickel" cx="38%" cy="35%" r="70%"><stop offset="0" stop-color="#f2f2ea"/><stop offset=".55" stop-color="#8e9086"/><stop offset="1" stop-color="#34362e"/></radialGradient>
    <radialGradient id="brass" cx="38%" cy="35%" r="70%"><stop offset="0" stop-color="#fbe7a8"/><stop offset=".55" stop-color="#b8913a"/><stop offset="1" stop-color="#5c4512"/></radialGradient>
    <linearGradient id="brassL" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#f6dc92"/><stop offset=".45" stop-color="#b08a34"/><stop offset="1" stop-color="#4a370e"/></linearGradient>
    <linearGradient id="chrome" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#e4e1d4"/><stop offset=".5" stop-color="#7c7a6e"/><stop offset="1" stop-color="#2d2c26"/></linearGradient>'''


def _lens_defs(name):
    hi, body, sh, glow = LENS[name]
    return f'''
    <radialGradient id="lensJ" cx="40%" cy="35%" r="65%"><stop offset="0" stop-color="{hi}"/><stop offset=".4" stop-color="{body}"/><stop offset="1" stop-color="{sh}"/></radialGradient>
    <radialGradient id="haloJ"><stop offset="0" stop-color="{glow}" stop-opacity=".7"/><stop offset="1" stop-color="{glow}" stop-opacity="0"/></radialGradient>'''


def _screws(fill, stroke):
    return f'''
  <g fill="{fill}" stroke="{stroke}" stroke-width=".6"><circle cx="6.5" cy="6.5" r="1.6"/><circle cx="57.5" cy="6.5" r="1.6"/><circle cx="6.5" cy="57.5" r="1.6"/></g>
  <path d="M5.6 5.6 L7.4 7.4 M56.4 6.5 H58.6 M6.5 56.4 V58.6" stroke="{stroke}" stroke-width=".6"/>'''


def case(name: str, small: bool = False) -> tuple[str, str]:
    d = COMMON_DEFS + _lens_defs(name)
    if name == "dispatch":
        # desert-tan ammo can: stamped steel, an embossed panel lip, black stencil, rust at the seams
        d += '''
    <linearGradient id="hull" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#c2a76c"/><stop offset="1" stop-color="#5a4824"/></linearGradient>
    <filter id="mottle" color-interpolation-filters="sRGB" x="0" y="0" width="100%" height="100%">
      <feTurbulence type="fractalNoise" baseFrequency=".18" numOctaves="2" seed="29" result="n"/>
      <feColorMatrix in="n" type="matrix" values="0 0 0 0 .36  0 0 0 0 .29  0 0 0 0 .15  0 0 0 -2.4 1.2" result="d"/>
      <feComposite in="d" in2="SourceGraphic" operator="in"/>
    </filter>
    <filter id="grime" color-interpolation-filters="sRGB" x="0" y="0" width="100%" height="100%">
      <feTurbulence type="fractalNoise" baseFrequency=".95" numOctaves="3" seed="11" result="n"/>
      <feColorMatrix in="n" type="matrix" values="0 0 0 0 .12  0 0 0 0 .09  0 0 0 0 .05  0 0 0 -1.6 1.15" result="d"/>
      <feComposite in="d" in2="SourceGraphic" operator="in"/>
    </filter>
    <filter id="stencil" x="-5%" y="-5%" width="110%" height="110%"><feTurbulence type="fractalNoise" baseFrequency="1.8" numOctaves="1" seed="3" result="g"/><feColorMatrix in="g" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 -1.4 1.6" result="m"/><feComposite in="SourceGraphic" in2="m" operator="in"/></filter>'''
        b = '''
  <!-- ammo-can steel -->
  <rect width="64" height="64" rx="14" fill="url(#hull)"/>
  <g clip-path="url(#tile)">
    <rect width="64" height="64" fill="#000" filter="url(#mottle)" opacity=".9"/>'''
        if not small:
            b += '''
    <rect width="64" height="64" fill="#000" filter="url(#grime)" opacity=".55"/>
    <!-- stamped ribs across the top and bottom -->
    <path d="M14 3 H50 M14 61 H50" stroke="#2e2410" stroke-opacity=".55" stroke-width="1.6" stroke-linecap="round"/>
    <path d="M14 2.4 H50 M14 60.4 H50" stroke="#f2e2b4" stroke-opacity=".45" stroke-width=".6" stroke-linecap="round"/>
    <path d="M5.4 8.4 Q6.2 16 5.3 24 L7.4 24 Q7.1 16 7.3 8.4 Z" fill="url(#rust)"/>
    <path d="M56.6 8.4 Q57.3 13 56.7 19 L58.5 19 Q58.2 13 58.2 8.4 Z" fill="url(#rust)" opacity=".8"/>
    <path d="M1.6 30 Q2.6 38 1.8 46 L3.6 46 Q3.6 38 3.1 30 Z" fill="url(#rust)" opacity=".6"/>
    <g fill="#5a4a30" stroke="#e8d8b0" stroke-opacity=".55" stroke-width=".3">
      <path d="M1.5 26 L3.6 25 L4.8 26.6 L4.2 29.6 L2 29.8 Z"/><path d="M43 1.5 L46.4 1.8 L45.6 3.3 L43.4 3 Z"/>
      <path d="M61 22 L62.6 21.4 L62.7 25.6 L61.6 25 Z"/>
    </g>
    <!-- stencil, black on tan -->
    <g filter="url(#stencil)" fill="#16120a" opacity=".85" font-family="DejaVu Sans Mono, monospace" font-weight="700" font-size="4.4" letter-spacing=".5">
      <text x="11.8" y="58.2">DSP</text><text x="24.6" y="58.2">07</text>
      <rect x="33.6" y="54.6" width="10" height=".9"/><rect x="33.6" y="56.8" width="7" height=".9"/>
    </g>'''
        b += '''
  </g>
  <rect x=".75" y=".75" width="62.5" height="62.5" rx="13.25" fill="none" stroke="#e8d8a8" stroke-opacity=".45" stroke-width="1.5"/>
  <!-- embossed lip around the panel -->
  <rect x="6.4" y="6.6" width="51.2" height="45.8" rx="3.6" fill="none" stroke="#2e2410" stroke-opacity=".55" stroke-width="1.2"/>
  <rect x="5.8" y="6" width="51.2" height="45.8" rx="3.6" fill="none" stroke="#f2e2b4" stroke-opacity=".4" stroke-width=".6"/>'''
        b += _screws("#2a2214", "#d0bc8c")
    elif name == "helm":
        # mid-century walnut/teak: warm satin wood grain, like a hi-fi cabinet or a bridge console's trim
        d += '''
    <linearGradient id="hull" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#b8743a"/><stop offset=".55" stop-color="#8a4e22"/><stop offset="1" stop-color="#4a250c"/></linearGradient>
    <filter id="grain" color-interpolation-filters="sRGB" x="0" y="0" width="100%" height="100%">
      <feTurbulence type="fractalNoise" baseFrequency=".012 .34" numOctaves="3" seed="12" result="n"/>
      <feDisplacementMap in="n" in2="n" scale="9" xChannelSelector="R" yChannelSelector="G" result="w"/>
      <feColorMatrix in="w" type="matrix" values="0 0 0 0 .22  0 0 0 0 .09  0 0 0 0 .02  0 0 0 -4.2 2.35" result="d"/>
      <feComposite in="d" in2="SourceGraphic" operator="in"/>
    </filter>
    <filter id="figure" color-interpolation-filters="sRGB" x="0" y="0" width="100%" height="100%">
      <feTurbulence type="fractalNoise" baseFrequency=".03 .9" numOctaves="2" seed="31" result="n"/>
      <feColorMatrix in="n" type="matrix" values="0 0 0 0 1  0 0 0 0 .82  0 0 0 0 .55  0 0 0 -3.4 1.75" result="d"/>
      <feComposite in="d" in2="SourceGraphic" operator="in"/>
    </filter>
    <linearGradient id="gloss" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff" stop-opacity=".22"/><stop offset=".5" stop-color="#fff" stop-opacity=".03"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>'''
        b = '''
  <!-- walnut and teak -->
  <rect width="64" height="64" rx="14" fill="url(#hull)"/>
  <g clip-path="url(#tile)">
    <rect width="64" height="64" fill="#000" filter="url(#grain)" opacity=".9"/>
    <rect width="64" height="64" fill="#000" filter="url(#figure)" opacity=".22"/>'''
        if not small:
            b += '''
    <g fill="none" stroke-linecap="round">
      <path d="M2.8 40 L7.4 39.2" stroke="#2a1204" stroke-opacity=".45" stroke-width=".4"/>
      <path d="M44 60.4 L50.6 59.8" stroke="#2a1204" stroke-opacity=".4" stroke-width=".35"/>
      <path d="M38 2.6 L44 3" stroke="#ffd8a8" stroke-opacity=".3" stroke-width=".3"/>
    </g>'''
        b += '''
    <path d="M4 1 H60 Q63 1 63 6 Q50 13 32 13 Q14 13 1 6 Q1 1 4 1 Z" fill="url(#gloss)"/>
  </g>
  <rect x=".75" y=".75" width="62.5" height="62.5" rx="13.25" fill="none" stroke="#e8b07a" stroke-opacity=".45" stroke-width="1.5"/>
  <rect x="1.6" y="1.6" width="60.8" height="60.8" rx="12.4" fill="none" stroke="#2a1204" stroke-opacity=".35" stroke-width=".6"/>'''
        b += _screws("#3a2408", "#e6c27a")
    elif name == "seer":
        # black crinkle (wrinkle) finish, as on radio sets and test gear, scuffed to bare steel at the edges
        d += '''
    <linearGradient id="hull" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#3a3a40"/><stop offset="1" stop-color="#0c0c0e"/></linearGradient>
    <filter id="crinkle" x="0" y="0" width="100%" height="100%" color-interpolation-filters="sRGB">
      <feTurbulence type="fractalNoise" baseFrequency="1.1" numOctaves="2" seed="14" result="n"/>
      <feDiffuseLighting in="n" surfaceScale="1.6" lighting-color="#fff" result="l"><feDistantLight azimuth="235" elevation="42"/></feDiffuseLighting>
      <feColorMatrix in="l" type="matrix" values="0 0 0 0 1  0 0 0 0 1  0 0 0 0 1  .9 0 0 0 -.55" result="h"/>
      <feComposite in="h" in2="SourceGraphic" operator="in"/>
    </filter>
    <filter id="crinkleS" x="0" y="0" width="100%" height="100%" color-interpolation-filters="sRGB">
      <feTurbulence type="fractalNoise" baseFrequency="1.1" numOctaves="2" seed="14" result="n"/>
      <feDiffuseLighting in="n" surfaceScale="1.6" lighting-color="#fff" result="l"><feDistantLight azimuth="235" elevation="42"/></feDiffuseLighting>
      <feColorMatrix in="l" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  -1 0 0 0 .55" result="h"/>
      <feComposite in="h" in2="SourceGraphic" operator="in"/>
    </filter>'''
        b = '''
  <!-- black crinkle paint -->
  <rect width="64" height="64" rx="14" fill="url(#hull)"/>
  <g clip-path="url(#tile)">
    <rect width="64" height="64" fill="#000" filter="url(#crinkleS)" opacity=".8"/>
    <rect width="64" height="64" fill="#000" filter="url(#crinkle)" opacity=".28"/>'''
        if not small:
            b += '''
    <g fill="#9a9ca2" stroke="#e6e8ec" stroke-opacity=".55" stroke-width=".25">
      <path d="M1.4 36 L3.2 35 L4.2 36.8 L3.6 39.6 L1.6 39.4 Z"/><path d="M36.6 1.3 L40 1.5 L39.4 3 L37 2.8 Z"/>
      <path d="M61 24 L62.6 23.4 L62.7 28 L61.6 27.4 Z"/><path d="M15 61.2 L18.4 60.7 L18.8 62.3 L15.8 62.6 Z"/>
    </g>
    <path d="M5.6 8.4 Q6.4 14 5.6 19 L7.4 19 Q7.2 14 7.3 8.4 Z" fill="url(#rust)" opacity=".7"/>
    <g fill="none" stroke="#d8dae0" stroke-linecap="round" stroke-opacity=".35" stroke-width=".35">
      <path d="M2.6 28 L6.8 25.4"/><path d="M22 2.6 L28.6 3.8"/><path d="M60.6 42 L61.6 47.6"/><path d="M40 60.6 L46.4 59"/>
    </g>'''
        b += '''
  </g>
  <rect x=".75" y=".75" width="62.5" height="62.5" rx="13.25" fill="none" stroke="#9a9ca4" stroke-opacity=".55" stroke-width="1.5"/>'''
        b += _screws("#0a0a0c", "#a4a6ae")
    else:
        # bare riveted aluminum: brushed skin, panel seams, rivet rows, white oxidation instead of rust
        d += '''
    <linearGradient id="hull" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#dfe2e6"/><stop offset=".5" stop-color="#a6abb2"/><stop offset="1" stop-color="#5e636b"/></linearGradient>
    <filter id="brushed" color-interpolation-filters="sRGB" x="0" y="0" width="100%" height="100%">
      <feTurbulence type="fractalNoise" baseFrequency=".015 1.6" numOctaves="2" seed="6" result="n"/>
      <feColorMatrix in="n" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 -2.2 1.25" result="d"/>
      <feComposite in="d" in2="SourceGraphic" operator="in"/>
    </filter>
    <filter id="oxide" color-interpolation-filters="sRGB" x="0" y="0" width="100%" height="100%">
      <feTurbulence type="fractalNoise" baseFrequency=".22" numOctaves="3" seed="44" result="n"/>
      <feColorMatrix in="n" type="matrix" values="0 0 0 0 .95  0 0 0 0 .95  0 0 0 0 .93  0 0 0 -3.2 1.45" result="d"/>
      <feComposite in="d" in2="SourceGraphic" operator="in"/>
    </filter>'''
        rivets = "".join(f'<circle cx="{x}" cy="2.9" r=".6"/><circle cx="{x}" cy="61.1" r=".6"/>' for x in range(14, 51, 6))
        rivets += "".join(f'<circle cx="2.9" cy="{y}" r=".6"/><circle cx="61.1" cy="{y}" r=".6"/>' for y in range(15, 50, 6))
        b = f'''
  <!-- riveted aluminum -->
  <rect width="64" height="64" rx="14" fill="url(#hull)"/>
  <g clip-path="url(#tile)">
    <rect width="64" height="64" fill="#2a2d33" filter="url(#brushed)" opacity=".35"/>'''
        if not small:
            b += f'''
    <rect width="64" height="64" fill="#000" filter="url(#oxide)" opacity=".55"/>
    <path d="M0 52.6 H64" stroke="#3a3e45" stroke-opacity=".7" stroke-width=".5"/><path d="M0 53.2 H64" stroke="#fff" stroke-opacity=".5" stroke-width=".4"/>
    <g fill="url(#nickel)" stroke="#3a3e45" stroke-width=".2">{rivets}</g>
    <g fill="none" stroke="#3a3e45" stroke-linecap="round" stroke-opacity=".45" stroke-width=".3">
      <path d="M2.6 30 L7 27.4"/><path d="M24 4.6 L31 5.4"/><path d="M60.6 40 L61.6 46"/><path d="M14 59 L20 57.6"/><path d="M44 57 L50 59.6"/>
    </g>
    <path d="M58 46 q1.6 2 .4 4" stroke="#000" stroke-opacity=".3" stroke-width="1" fill="none"/>'''
        b += '''
  </g>
  <rect x=".75" y=".75" width="62.5" height="62.5" rx="13.25" fill="none" stroke="#f4f6f8" stroke-opacity=".7" stroke-width="1.5"/>
  <rect x="1.5" y="1.5" width="61" height="61" rx="12.5" fill="none" stroke="#4a4e56" stroke-opacity=".35" stroke-width=".5"/>'''
        b += _screws("#5e636b", "#e8eaee")
    return d, b


LAMP ='''

  <!-- lamp: jewel in a knurled chrome bezel -->
  <g>
    <circle cx="57" cy="57" r="6.5" fill="url(#haloJ)" clip-path="url(#tile)"/>
    <circle cx="57" cy="57" r="3.6" fill="#11120c"/>
    <circle cx="57" cy="57" r="3.3" fill="url(#chrome)"/>
    <circle cx="57" cy="57" r="3.3" fill="none" stroke="#1d1c17" stroke-width=".5" stroke-dasharray=".45 .45" opacity=".7"/>
    <circle cx="57" cy="57" r="2.4" fill="url(#lensJ)"/>
    <path d="M54.6 57 H59.4 M57 54.6 V59.4 M55.3 55.3 L58.7 58.7 M58.7 55.3 L55.3 58.7" stroke="#000" stroke-opacity=".18" stroke-width=".3"/>
    <ellipse cx="56.2" cy="56.1" rx=".9" ry=".55" fill="#fff" opacity=".75" transform="rotate(-35 56.2 56.1)"/>
  </g>'''


def panel(x=8.6, y=8.6, w=46.8, h=41.8, fill="url(#face)") -> str:
    rivets = "".join(
        f'<circle cx="{cx}" cy="{cy}" r=".55"/>'
        for cx in (x + 2, x + w - 2) for cy in (y + 2.4, y + h / 2, y + h - 2.4))
    return f'''
  <rect x="{x + .8}" y="{y + 1.2}" width="{w - .8}" height="{h - .8}" rx="2" fill="#000" opacity=".55" filter="url(#blur)"/>
  <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="2" fill="{fill}" stroke="url(#frame)" stroke-width="1.8"/>
  <path d="M{x + 1.4} {y + 1.6} H{x + w - 1.4}" stroke="#fff" stroke-opacity=".07" stroke-width=".5"/>
  <g fill="url(#nickel)" stroke="#12161b" stroke-width=".2">{rivets}</g>'''


# ---------------------------------------------------------------- Dispatch: T-card work board
def dispatch() -> tuple[str, str]:
    defs = '''
    <linearGradient id="face" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#23201d"/><stop offset="1" stop-color="#0c0b0a"/></linearGradient>
    <linearGradient id="manila" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#f3e6bd"/><stop offset="1" stop-color="#c9b47e"/></linearGradient>
    <linearGradient id="redc" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ff7a62"/><stop offset="1" stop-color="#b8281a"/></linearGradient>
    <linearGradient id="cyanc" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#8af2ff"/><stop offset="1" stop-color="#1b93a8"/></linearGradient>
    <linearGradient id="slot" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#000"/><stop offset="1" stop-color="#3a3530"/></linearGradient>'''
    p = [panel()]
    cols = [(12.4, "a"), (27.2, "b"), (42, "c")]
    colw = 10.6
    # column header plates
    for cx, _ in cols:
        p.append(f'<rect x="{cx}" y="10.9" width="{colw}" height="2.8" rx=".4" fill="url(#brassL)" stroke="#2a2008" stroke-width=".25"/>'
                 f'<path d="M{cx + 1.6} 12.3 H{cx + 6.4}" stroke="#3a2c0a" stroke-width=".7" stroke-opacity=".8"/>')
    # rows of slots + card heads
    rows = [17.4, 21.8, 26.2, 30.6, 35, 39.4, 43.8]
    fills = {
        "a": ["manila", "redc", "manila", "manila", "cyanc", "manila", None],
        "b": ["manila", "manila", "cyanc", "manila", "manila", "manila", None],
        "c": ["cyanc", "manila", "manila", "manila", None, None, None],
    }
    for cx, key in cols:
        for i, ry in enumerate(rows):
            p.append(f'<rect x="{cx - .3}" y="{ry + 2.6}" width="{colw + .6}" height="1" rx=".3" fill="url(#slot)"/>')
            f = fills[key][i]
            if f and not (key == "a" and i == 1):
                # body peeking under the head, then the head
                p.append(f'<rect x="{cx + 2.2}" y="{ry + 2}" width="{colw - 4.4}" height="1.6" fill="url(#{f})" opacity=".85"/>'
                         f'<rect x="{cx}" y="{ry}" width="{colw}" height="2.7" rx=".35" fill="url(#{f})" stroke="#000" stroke-opacity=".5" stroke-width=".25"/>'
                         f'<path d="M{cx + 1.2} {ry + 1.35} H{cx + 4.2 + (i * 1.3) % 3.4}" stroke="#2a2016" stroke-opacity=".55" stroke-width=".45" stroke-linecap="round"/>')
    # empty slot where the urgent card came out
    a = cols[0][0]
    # the urgent card, pulled up and out, tilted
    p.append(f'''
  <g transform="rotate(-7 {a + 5.3} 26)">
    <rect x="{a + 1.4}" y="16.4" width="10" height="20" rx=".6" fill="#000" opacity=".55" filter="url(#blur)"/>
    <path d="M{a - .4} 14.6 H{a + 11} V18.2 H{a + 8.6} V35.4 H{a + 2} V18.2 H{a - .4} Z" fill="url(#redc)" stroke="#3a0904" stroke-width=".35"/>
    <path d="M{a + .8} 16.4 H{a + 7.4}" stroke="#fff" stroke-opacity=".85" stroke-width=".6" stroke-linecap="round"/>
    <g stroke="#3a0904" stroke-opacity=".55" stroke-width=".4" stroke-linecap="round">
      <path d="M{a + 3} 20.6 H{a + 7.6}"/><path d="M{a + 3} 22.6 H{a + 6.8}"/><path d="M{a + 3} 24.6 H{a + 7.6}"/><path d="M{a + 3} 26.6 H{a + 5.8}"/>
    </g>
    <circle cx="{a + 5.3}" cy="31.4" r="1.9" fill="#fff4ee" stroke="#3a0904" stroke-width=".3"/>
    <path d="M{a + 5.3} 31.4 V30 M{a + 5.3} 31.4 L{a + 6.3} 32" stroke="#3a0904" stroke-width=".3" stroke-linecap="round"/>
  </g>''')
    # glass reflection
    p.append('<path d="M10 30 L30 10 L37 10 L10 37 Z" fill="#fff" opacity=".03"/>')
    return defs, "".join(p)


# ---------------------------------------------------------------- Helm: engine-order telegraph
def helm() -> tuple[str, str]:
    cx, cy, R = 32, 29.5, 21.5
    defs = f'''
    <radialGradient id="enamel" cx="45%" cy="35%" r="70%"><stop offset="0" stop-color="#fbf5e4"/><stop offset=".8" stop-color="#d9cfb2"/><stop offset="1" stop-color="#a99c78"/></radialGradient>
    <radialGradient id="glass" cx="40%" cy="30%" r="80%"><stop offset="0" stop-color="#fff" stop-opacity=".22"/><stop offset=".5" stop-color="#fff" stop-opacity="0"/></radialGradient>
    <linearGradient id="ringB" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#ffe9a6"/><stop offset=".35" stop-color="#c79a3e"/><stop offset=".7" stop-color="#7a5a18"/><stop offset="1" stop-color="#3c2a08"/></linearGradient>
    <clipPath id="dial"><circle cx="{cx}" cy="{cy}" r="{R - 3.6}"/></clipPath>'''
    p = [f'''
  <circle cx="{cx + .9}" cy="{cy + 1.4}" r="{R}" fill="#000" opacity=".55" filter="url(#blur)"/>
  <circle cx="{cx}" cy="{cy}" r="{R}" fill="url(#ringB)" stroke="#2a1d05" stroke-width=".4"/>
  <circle cx="{cx}" cy="{cy}" r="{R - 1.4}" fill="none" stroke="#fff3c4" stroke-opacity=".35" stroke-width=".4"/>
  <circle cx="{cx}" cy="{cy}" r="{R - 3.2}" fill="#1a1408"/>
  <g clip-path="url(#dial)">
    <circle cx="{cx}" cy="{cy}" r="{R}" fill="url(#enamel)"/>''']
    # sectors across the upper half: ahead (right) / astern (left); center stop is red
    r_in, r_out = 6.5, R - 3.6
    angles = [-180, -144, -112, -68, -36, 0]
    colors = ["#e9e1c8", "#d8cba4", "#c0392b", "#d8cba4", "#e9e1c8"]
    for i in range(5):
        a0, a1 = math.radians(angles[i]), math.radians(angles[i + 1])
        pts = (f"M{cx + r_in * math.cos(a0):.2f} {cy + r_in * math.sin(a0):.2f} "
               f"L{cx + r_out * math.cos(a0):.2f} {cy + r_out * math.sin(a0):.2f} "
               f"A{r_out} {r_out} 0 0 1 {cx + r_out * math.cos(a1):.2f} {cy + r_out * math.sin(a1):.2f} "
               f"L{cx + r_in * math.cos(a1):.2f} {cy + r_in * math.sin(a1):.2f} "
               f"A{r_in} {r_in} 0 0 0 {cx + r_in * math.cos(a0):.2f} {cy + r_in * math.sin(a0):.2f} Z")
        p.append(f'<path d="{pts}" fill="{colors[i]}" stroke="#3a2c10" stroke-width=".35"/>')
        # engraved word, drawn as a short dark stroke along the arc
        am = (angles[i] + angles[i + 1]) / 2
        rr = (r_in + r_out) / 2 + 1.2
        tx, ty = cx + rr * math.cos(math.radians(am)), cy + rr * math.sin(math.radians(am))
        ink = "#fff6e6" if i == 2 else "#2a2010"
        p.append(f'<rect x="{tx - 2.4:.2f}" y="{ty - .45:.2f}" width="4.8" height=".9" rx=".3" fill="{ink}" opacity=".8" transform="rotate({am + 90:.1f} {tx:.2f} {ty:.2f})"/>')
    # lower half: dark nameplate field
    p.append(f'''
    <path d="M{cx - R} {cy + .8} H{cx + R} V{cy + R} H{cx - R} Z" fill="#14110a"/>
    <rect x="{cx - 8}" y="{cy + 6}" width="16" height="4.4" rx=".6" fill="url(#brassL)" stroke="#2a1d05" stroke-width=".3"/>
    <path d="M{cx - 5.6} {cy + 8.2} H{cx + 5.6}" stroke="#3a2a08" stroke-width=".8" stroke-dasharray="1.2 .6"/>
    <circle cx="{cx}" cy="{cy}" r="{R}" fill="url(#glass)"/>
  </g>''')
    # handle: set to ahead, an arm through the center to a grip past the rim
    ang = math.radians(-52)
    ex, ey = cx + (R + 1.2) * math.cos(ang), cy + (R + 1.2) * math.sin(ang)
    bx, by = cx - 5 * math.cos(ang), cy - 5 * math.sin(ang)
    p.append(f'''
  <path d="M{bx:.2f} {by:.2f} L{ex:.2f} {ey:.2f}" stroke="#000" stroke-opacity=".5" stroke-width="3.2" stroke-linecap="round" transform="translate(.8 1.2)" filter="url(#blur)"/>
  <path d="M{bx:.2f} {by:.2f} L{ex:.2f} {ey:.2f}" stroke="#2a1d05" stroke-width="3" stroke-linecap="round"/>
  <path d="M{bx:.2f} {by:.2f} L{ex:.2f} {ey:.2f}" stroke="url(#ringB)" stroke-width="2.2" stroke-linecap="round"/>
  <path d="M{bx:.2f} {by:.2f} L{ex:.2f} {ey:.2f}" stroke="#fff4c8" stroke-opacity=".55" stroke-width=".5" stroke-linecap="round" transform="translate(-.4 -.3)"/>
  <circle cx="{ex:.2f}" cy="{ey:.2f}" r="3" fill="#000" opacity=".45" filter="url(#blur)"/>
  <circle cx="{ex:.2f}" cy="{ey:.2f}" r="2.6" fill="url(#brass)" stroke="#2a1d05" stroke-width=".35"/>
  <ellipse cx="{ex - .8:.2f}" cy="{ey - .9:.2f}" rx="1" ry=".55" fill="#fff" opacity=".45" transform="rotate(-35 {ex - .8:.2f} {ey - .9:.2f})"/>
  <circle cx="{cx}" cy="{cy}" r="3.4" fill="url(#brass)" stroke="#2a1d05" stroke-width=".4"/>
  <circle cx="{cx}" cy="{cy}" r="1.1" fill="#3a2a08"/>''')
    return defs, "".join(p)


# ---------------------------------------------------------------- Seer: lens with an iris and a glowing eye
def seer() -> tuple[str, str]:
    cx, cy = 32, 29.5
    hi, body, sh, glow = LENS["seer"]
    defs = f'''
    <radialGradient id="barrel" cx="50%" cy="50%" r="50%"><stop offset=".6" stop-color="#050506"/><stop offset="1" stop-color="#2a2a2e"/></radialGradient>
    <linearGradient id="ringB" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#ffe9a6"/><stop offset=".35" stop-color="#c79a3e"/><stop offset=".7" stop-color="#7a5a18"/><stop offset="1" stop-color="#3c2a08"/></linearGradient>
    <linearGradient id="rubber" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#4a4a4e"/><stop offset=".5" stop-color="#1a1a1d"/><stop offset="1" stop-color="#050506"/></linearGradient>
    <radialGradient id="iris" cx="50%" cy="50%" r="50%"><stop offset="0" stop-color="#3a3740"/><stop offset="1" stop-color="#121116"/></radialGradient>
    <radialGradient id="eye" cx="50%" cy="50%" r="50%"><stop offset="0" stop-color="{hi}"/><stop offset=".3" stop-color="{body}"/><stop offset=".75" stop-color="{sh}"/><stop offset="1" stop-color="#1a0410"/></radialGradient>
    <radialGradient id="eyeHalo"><stop offset="0" stop-color="{glow}" stop-opacity=".75"/><stop offset="1" stop-color="{glow}" stop-opacity="0"/></radialGradient>
    <linearGradient id="coat" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#b967ff" stop-opacity=".55"/><stop offset=".5" stop-color="#36f9f6" stop-opacity=".25"/><stop offset="1" stop-color="#36f9f6" stop-opacity="0"/></linearGradient>
    <clipPath id="glassC"><circle cx="{cx}" cy="{cy}" r="13"/></clipPath>'''
    p = [f'''
  <circle cx="{cx + .9}" cy="{cy + 1.4}" r="22.5" fill="#000" opacity=".55" filter="url(#blur)"/>
  <circle cx="{cx}" cy="{cy}" r="22.5" fill="url(#rubber)" stroke="#000" stroke-width=".4"/>
  <circle cx="{cx}" cy="{cy}" r="21.6" fill="none" stroke="#6a6a70" stroke-opacity=".7" stroke-width="1.2" stroke-dasharray=".5 .7"/>
  <circle cx="{cx}" cy="{cy}" r="19.6" fill="url(#ringB)" stroke="#2a1d05" stroke-width=".4"/>''']
    # engraved focus scale on the brass ring
    ticks = []
    for i in range(36):
        a = math.radians(i * 10 - 90)
        r0 = 17.4 if i % 3 else 16.6
        ticks.append(f"M{cx + r0 * math.cos(a):.2f} {cy + r0 * math.sin(a):.2f} L{cx + 18.9 * math.cos(a):.2f} {cy + 18.9 * math.sin(a):.2f}")
    p.append(f'<path d="{" ".join(ticks)}" stroke="#2a1d05" stroke-width=".35" stroke-opacity=".85"/>')
    p.append(f'''
  <circle cx="{cx}" cy="{cy}" r="16" fill="#0b0b0d" stroke="#000" stroke-width=".4"/>
  <circle cx="{cx}" cy="{cy}" r="14.6" fill="url(#barrel)"/>
  <circle cx="{cx}" cy="{cy}" r="13" fill="url(#iris)"/>''')
    # iris blades around a heptagonal opening
    n, ro = 7, 6.4
    poly = [(cx + ro * math.cos(math.radians(360 / n * k - 90)), cy + ro * math.sin(math.radians(360 / n * k - 90))) for k in range(n)]
    blades = []
    for k in range(n):
        x0, y0 = poly[k]
        x1, y1 = poly[(k + 1) % n]
        a = math.radians(360 / n * k - 90 + 25)
        blades.append(f'<path d="M{x0:.2f} {y0:.2f} L{x1:.2f} {y1:.2f} L{cx + 13.2 * math.cos(a + .9):.2f} {cy + 13.2 * math.sin(a + .9):.2f} '
                      f'L{cx + 13.2 * math.cos(a):.2f} {cy + 13.2 * math.sin(a):.2f} Z" fill="#26242b" stroke="#55525e" stroke-width=".3" stroke-opacity=".8"/>')
    p.append(f'<g clip-path="url(#glassC)">{"".join(blades)}')
    pts = " ".join(f"{x:.2f},{y:.2f}" for x, y in poly)
    p.append(f'''
    <circle cx="{cx}" cy="{cy}" r="9" fill="url(#eyeHalo)"/>
    <polygon points="{pts}" fill="url(#eye)" filter="url(#glow)"/>
    <circle cx="{cx}" cy="{cy}" r="2.2" fill="#14030c"/>
    <path d="M{cx - 13} {cy - 3} A13 13 0 0 1 {cx + 3} {cy - 13}" fill="none" stroke="url(#coat)" stroke-width="2.2"/>
    <path d="M{cx + 12} {cy + 5} A13 13 0 0 1 {cx + 3} {cy + 12.5}" fill="none" stroke="#36f9f6" stroke-opacity=".18" stroke-width="1.4"/>
  </g>
  <ellipse cx="{cx - 4.6}" cy="{cy - 5.4}" rx="3" ry="1.5" fill="#fff" opacity=".55" transform="rotate(-35 {cx - 4.6} {cy - 5.4})"/>
  <circle cx="{cx + 2.4}" cy="{cy - 1.8}" r=".7" fill="#fff" opacity=".7"/>''')
    return defs, "".join(p)


# ---------------------------------------------------------------- Conn: the console screen
def conn() -> tuple[str, str]:
    defs = '''
    <linearGradient id="face" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#202226"/><stop offset="1" stop-color="#0a0b0d"/></linearGradient>
    <radialGradient id="crt" cx="50%" cy="45%" r="70%"><stop offset="0" stop-color="#11161a"/><stop offset=".75" stop-color="#080b0d"/><stop offset="1" stop-color="#020303"/></radialGradient>
    <radialGradient id="vig" cx="50%" cy="50%" r="70%"><stop offset=".55" stop-color="#000" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity=".7"/></radialGradient>
    <pattern id="scan" width="1" height=".8" patternUnits="userSpaceOnUse"><rect width="1" height=".35" fill="#000" opacity=".35"/></pattern>
    <clipPath id="scr"><rect x="11.6" y="11.4" width="40.8" height="31.6" rx="5"/></clipPath>'''
    p = [panel(8.6, 8.6, 46.8, 37.6)]
    p.append('''
  <rect x="11" y="10.8" width="42" height="32.8" rx="5.6" fill="#000"/>
  <rect x="11.6" y="11.4" width="40.8" height="31.6" rx="5" fill="url(#crt)"/>
  <g clip-path="url(#scr)">''')
    # pane dividers
    p.append('<path d="M32 12 V43 M12 27.2 H52" stroke="#9fb4c0" stroke-opacity=".35" stroke-width=".5"/>')
    # top-left: radar sweep (Sigint green)
    p.append('''
    <g filter="url(#glow)">
      <circle cx="22" cy="20" r="5.4" fill="none" stroke="#7dff4a" stroke-opacity=".55" stroke-width=".45"/>
      <circle cx="22" cy="20" r="2.7" fill="none" stroke="#7dff4a" stroke-opacity=".45" stroke-width=".4"/>
      <path d="M22 20 L26.6 17.2 A5.4 5.4 0 0 1 27.3 20.9 Z" fill="#7dff4a" opacity=".35"/>
      <path d="M22 20 L26.6 17.2" stroke="#c8ff9a" stroke-width=".6"/>
      <circle cx="24.6" cy="17.9" r=".7" fill="#eaffd0"/>
    </g>''')
    # top-right: graph (Lattice violet)
    p.append('''
    <g filter="url(#glow)" stroke="#b49bff" stroke-width=".55" fill="#0a0812">
      <path d="M36.4 16.6 L42 20.4 L48 15.6 M42 20.4 L46.6 24 M36.4 16.6 L37.6 23.6 L42 20.4" fill="none"/>
      <circle cx="36.4" cy="16.6" r="1.1"/><circle cx="48" cy="15.6" r="1.1"/><circle cx="46.6" cy="24" r="1.1"/><circle cx="37.6" cy="23.6" r="1.1"/>
      <circle cx="42" cy="20.4" r="1.5" fill="#b49bff"/>
    </g>''')
    # bottom-left: work queue bars (Dispatch amber-red)
    p.append('''
    <g filter="url(#glow)">
      <rect x="15.2" y="30.4" width="11" height="1.5" rx=".3" fill="#ffb03a" opacity=".85"/>
      <rect x="15.2" y="33.2" width="7.2" height="1.5" rx=".3" fill="#ffb03a" opacity=".7"/>
      <rect x="15.2" y="36" width="13.4" height="1.5" rx=".3" fill="#ff5a40" opacity=".95"/>
      <rect x="15.2" y="38.8" width="4.6" height="1.5" rx=".3" fill="#ffb03a" opacity=".6"/>
    </g>''')
    # bottom-right: command prompt (Relay cyan) with a block cursor
    p.append('''
    <g filter="url(#glow)" stroke="#5ff0ff" stroke-width=".7" stroke-linecap="round">
      <path d="M35.6 31 l1.2 1 l-1.2 1" fill="none"/>
      <path d="M38.4 32 H45.6" stroke-opacity=".75"/>
      <path d="M35.6 35.2 H42.4" stroke-opacity=".5"/>
      <path d="M35.6 38.4 l1.2 1 l-1.2 1" fill="none"/>
      <rect x="38.2" y="38.5" width="1.8" height="1.9" fill="#5ff0ff" stroke="none"/>
    </g>''')
    p.append('''
    <rect x="11" y="11" width="42" height="33" fill="url(#scan)"/>
    <rect x="11" y="11" width="42" height="33" fill="url(#vig)"/>
    <path d="M12 26 Q16 13 30 12.2 L36 12 Q20 14 14 30 Z" fill="#fff" opacity=".07"/>
  </g>''')
    # a row of keys under the screen, with one toggle up
    keys = []
    for i, x in enumerate([12.6, 18.6, 24.6, 30.6]):
        keys.append(f'<rect x="{x}" y="49.2" width="4.6" height="4" rx=".8" fill="#000" opacity=".5" filter="url(#blur)"/>'
                    f'<rect x="{x}" y="48.6" width="4.6" height="4" rx=".8" fill="url(#chrome)" stroke="#111" stroke-width=".3"/>'
                    f'<rect x="{x + .6}" y="49.1" width="3.4" height="2.6" rx=".5" fill="{["#2c2d31", "#2c2d31", "#2c2d31", "#2c2d31"][i]}"/>')
    p.append("".join(keys))
    p.append('''
  <circle cx="41.6" cy="50.6" r="2.4" fill="url(#chrome)" stroke="#111" stroke-width=".3"/>
  <circle cx="41.6" cy="50.6" r="1.4" fill="#1a1b1e"/>
  <path d="M41.6 50.6 L42.6 47.4" stroke="#d8d8d0" stroke-width="1" stroke-linecap="round"/>
  <circle cx="42.6" cy="47.4" r=".8" fill="url(#nickel)"/>''')
    return defs, "".join(p)


def build(name: str, small: bool = False) -> str:
    cdefs, cbody = case(name, small)
    idefs, ibody = {"dispatch": dispatch, "helm": helm, "seer": seer, "conn": conn}[name]()
    if small:
        # favicon: plain case, the instrument scaled up so it reads at 16 to 32 px
        ibody = f'<g transform="translate(32 29.5) scale(1.22) translate(-32 -29.5)">{ibody}</g>'
    label = LABEL[name].replace(" in a worn", " in a")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64" role="img" aria-label="{label}">\n'
            f'  <defs>{cdefs}{idefs}\n  </defs>\n{cbody}\n  <!-- instrument -->\n{ibody}\n{LAMP}\n</svg>\n')


if __name__ == "__main__":
    out = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    out.mkdir(parents=True, exist_ok=True)
    for n in CASES:
        (out / f"{n}.svg").write_text(build(n))
        (out / f"{n}-favicon.svg").write_text(build(n, small=True))
        print(out / f"{n}.svg")
