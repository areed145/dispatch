"""Turn a family logo into a full-bleed tile: the instrument fills the icon, with no painted metal case."""
import re, sys

def fullbleed(svg: str, start: str, bg: str, s: float, c: tuple[float, float], to: tuple[float, float] = (32, 32)) -> str:
    head, rest = svg.split("</defs>", 1)
    i = rest.index(start)
    j = rest.index("<!-- lamp")
    inst, lamp = rest[i:j], rest[j:]
    inst = re.sub(r'<rect [^>]*opacity="\.55" filter="url\(#blur\)"/>', "", inst, count=1)
    inst = re.sub(r'<rect x="8\.6" y="8\.6" [^>]*stroke="url\(#frame\)" stroke-width="1\.8"/>', "", inst, count=1)
    inst = re.sub(r'<path d="M[\d.]+ [\d.]+ H[\d.]+" stroke="#fff" stroke-opacity="\.07" stroke-width="\.5"/>', "", inst, count=1)
    head = head.replace('<clipPath id="board"><rect x="9.4" y="9.4" width="45.2" height="40.2" rx="1.4"/></clipPath>', '<clipPath id="board"><rect x="-20" y="-20" width="104" height="104"/></clipPath>')
    inst = re.sub(r'<g fill="url\(#nickel\)" stroke="#12161b" stroke-width="\.2">.*?</g>', "", inst, flags=re.S)
    inst = re.sub(r'<circle cx="(10\.6|53\.4)" cy="[\d.]+" r="\.55"[^>]*/>', "", inst)
    cx, cy = c
    tx, ty = to
    body = f'''
  <!-- full-bleed: the instrument is the whole tile -->
  <rect width="64" height="64" rx="14" fill="{bg}"/>
  <g clip-path="url(#tile)">
    <g transform="translate({tx} {ty}) scale({s}) translate({-cx} {-cy})">
{inst}
    </g>
    <rect x="-1" y="-1" width="66" height="66" rx="15" fill="none" stroke="#000" stroke-opacity=".55" stroke-width="3" filter="url(#blur)"/>
  </g>
  <rect x=".4" y=".4" width="63.2" height="63.2" rx="13.6" fill="none" stroke="#fff" stroke-opacity=".14" stroke-width=".8"/>
  '''
    return head + "</defs>" + body + lamp

if __name__ == "__main__":
    pass
